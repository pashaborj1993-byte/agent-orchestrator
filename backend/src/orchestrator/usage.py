"""What each user spends on model calls, and the limits on it.

`MeteredLLM` wraps the provider chain. Before every call it checks the user's budget and the
budget for everyone; after every call it records the tokens and cost, even if the call failed
after the provider had already charged for it.

The check runs before a call and the cost is known after it, so spending can pass a budget by
the calls that were already under way: at most (tasks running x 5 workers) calls, each capped
by LLM_MAX_OUTPUT_TOKENS.
"""

import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from orchestrator import metrics
from orchestrator.llm.base import LLM, T, TokenUsage, collect_usage
from orchestrator.runctx import Run, current_run
from orchestrator.store.models import MonthlyUsage, Task, User

MICROS = 1_000_000
Prices = dict[str, tuple[float, float]]


class BudgetExceededError(Exception):
    pass


def month_of(now: datetime) -> str:
    return now.strftime("%Y-%m")


def next_month(now: datetime) -> datetime:
    year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Spend:
    user_micros: int
    user_budget_micros: int
    total_micros: int
    total_budget_micros: int


class UsageStore:
    def __init__(
        self, engine: AsyncEngine, prices: Prices, user_budget_usd: float, total_budget_usd: float
    ) -> None:
        self._session = async_sessionmaker(engine, expire_on_commit=False)
        self._insert: Any = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
        self._prices = prices
        self._user_budget = round(user_budget_usd * MICROS)
        self._total_budget = round(total_budget_usd * MICROS)

    def cost_micros(self, u: TokenUsage) -> int:
        # USD per million tokens is the same number as micro-USD per token.
        price_in, price_out = self._prices.get(u.model, (0.0, 0.0))
        return math.ceil(u.input_tokens * price_in + u.output_tokens * price_out)

    async def spend(self, user_id: uuid.UUID) -> Spend:
        month = month_of(datetime.now(UTC))
        total = (
            select(func.coalesce(func.sum(MonthlyUsage.cost_micros), 0))
            .where(MonthlyUsage.month == month)
            .scalar_subquery()
        )
        mine = (
            select(func.coalesce(func.sum(MonthlyUsage.cost_micros), 0))
            .where(MonthlyUsage.month == month, MonthlyUsage.user_id == user_id)
            .scalar_subquery()
        )
        budget = select(User.budget_micros).where(User.id == user_id).scalar_subquery()
        async with self._session() as s:
            row = (await s.execute(select(mine, budget, total))).one()
        return Spend(
            user_micros=int(row[0]),
            user_budget_micros=self._user_budget if row[1] is None else int(row[1]),
            total_micros=int(row[2]),
            total_budget_micros=self._total_budget,
        )

    async def check(self, user_id: uuid.UUID) -> None:
        s = await self.spend(user_id)
        if s.user_micros >= s.user_budget_micros:
            raise BudgetExceededError("You have used up your budget for this month.")
        if s.total_micros >= s.total_budget_micros:
            raise BudgetExceededError("This service has used up its budget for this month.")

    async def total_micros(self) -> int:
        stmt = select(func.coalesce(func.sum(MonthlyUsage.cost_micros), 0)).where(
            MonthlyUsage.month == month_of(datetime.now(UTC))
        )
        async with self._session() as s:
            return int(await s.scalar(stmt) or 0)

    async def by_model(self, user_id: uuid.UUID) -> list[MonthlyUsage]:
        stmt = (
            select(MonthlyUsage)
            .where(
                MonthlyUsage.month == month_of(datetime.now(UTC)),
                MonthlyUsage.user_id == user_id,
            )
            .order_by(MonthlyUsage.cost_micros.desc())
        )
        async with self._session() as s:
            return list((await s.scalars(stmt)).all())

    async def record(self, run: Run, used: list[TokenUsage]) -> None:
        if not used:
            return
        month, task_cost = month_of(datetime.now(UTC)), 0
        async with self._session() as s, s.begin():
            for u in sorted(used, key=lambda u: u.model):  # same lock order in every process
                cost = self.cost_micros(u)
                task_cost += cost
                stmt = self._insert(MonthlyUsage).values(
                    month=month, user_id=run.user_id, model=u.model, calls=1,
                    input_tokens=u.input_tokens, output_tokens=u.output_tokens, cost_micros=cost,
                )  # fmt: skip
                await s.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["month", "user_id", "model"],
                        set_={
                            c: getattr(MonthlyUsage, c) + getattr(stmt.excluded, c)
                            for c in ("calls", "input_tokens", "output_tokens", "cost_micros")
                        },
                    )
                )
                metrics.LLM_TOKENS.labels(u.model, "input").inc(u.input_tokens)
                metrics.LLM_TOKENS.labels(u.model, "output").inc(u.output_tokens)
                metrics.LLM_COST.labels(u.model).inc(cost / MICROS)
            # Also refreshes updated_at, which tells the sweeper this task is alive.
            await s.execute(
                update(Task)
                .where(Task.id == run.task_id)
                .values(cost_micros=Task.cost_micros + task_cost)
            )


class MeteredLLM:
    name = "metered"

    def __init__(self, inner: LLM, usage: UsageStore) -> None:
        self._inner, self._usage = inner, usage

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        run = current_run()
        await self._usage.check(run.user_id)
        with collect_usage() as used:
            try:
                return await self._inner.structured(system, user, schema)
            finally:
                await self._usage.record(run, used)
