"""Budgets, cost tracking and the limit on active tasks."""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from conftest import TEST_PRICES, add_user
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from orchestrator.agents.schemas import FinalAnswer
from orchestrator.llm.base import AllProvidersFailedError, TokenUsage
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM
from orchestrator.runctx import Run, running
from orchestrator.store.repository import TaskRepository, TooManyActiveTasksError
from orchestrator.usage import BudgetExceededError, MeteredLLM, UsageStore, next_month


async def make_run(engine: AsyncEngine, email: str = "a@example.com") -> Run:
    user = await add_user(engine, email)
    task = await TaskRepository(engine).create(user, "x")
    return Run(user_id=user, task_id=task.id)


async def test_cost_is_added_up_per_user_and_task(engine: AsyncEngine) -> None:
    store = UsageStore(engine, TEST_PRICES, 5, 50)
    run = await make_run(engine)
    await store.record(run, [TokenUsage("mock", 1000, 200), TokenUsage("mock", 1000, 200)])
    await store.record(run, [TokenUsage("ollama/free", 5000, 5000)])
    # 2 x (1000 tokens at $1 + 200 tokens at $5 per million) = $0.004
    assert (await store.spend(run.user_id)).user_micros == 4000
    paid, free = await store.by_model(run.user_id)
    assert (paid.calls, paid.input_tokens, paid.output_tokens) == (2, 2000, 400)
    assert (free.model, free.cost_micros) == ("ollama/free", 0)
    assert (await TaskRepository(engine).get(run.task_id)).cost_usd == 0.004


async def test_parallel_calls_are_all_counted(engine: AsyncEngine) -> None:
    store = UsageStore(engine, TEST_PRICES, 5, 50)
    run = await make_run(engine)
    await asyncio.gather(*(store.record(run, [TokenUsage("mock", 100, 0)]) for _ in range(20)))
    assert (await store.spend(run.user_id)).user_micros == 2000


async def test_budget_stops_calls_for_the_user_and_for_everyone(engine: AsyncEngine) -> None:
    store = UsageStore(engine, TEST_PRICES, user_budget_usd=0.001, total_budget_usd=0.0015)
    ada, bob = await make_run(engine), await make_run(engine, "b@example.com")
    eve = await make_run(engine, "e@example.com")
    llm = MeteredLLM(MockLLM(), store)
    await store.record(ada, [TokenUsage("mock", 1000, 0)])
    with running(ada), pytest.raises(BudgetExceededError, match="You have used"):
        await llm.structured("s", "Task: x", FinalAnswer)
    with running(bob):  # his own budget is untouched, and there is some left overall
        await llm.structured("s", "Task: x", FinalAnswer)
    with running(eve), pytest.raises(BudgetExceededError, match="This service"):
        await llm.structured("s", "Task: x", FinalAnswer)


async def test_failed_calls_are_charged_too(engine: AsyncEngine) -> None:
    class PaidThenBroken(MockLLM):
        async def structured(self, system, user, schema):  # type: ignore[no-untyped-def]
            await super().structured(system, user, schema)
            raise ValueError("unusable answer")

    store = UsageStore(engine, TEST_PRICES, 5, 50)
    run = await make_run(engine)
    with running(run), pytest.raises(AllProvidersFailedError):
        await MeteredLLM(FallbackLLM([PaidThenBroken()]), store).structured("s", "u", FinalAnswer)
    assert (await store.spend(run.user_id)).user_micros > 0


async def test_model_calls_outside_a_task_are_refused(engine: AsyncEngine) -> None:
    llm = MeteredLLM(MockLLM(), UsageStore(engine, TEST_PRICES, 5, 50))
    with pytest.raises(RuntimeError, match="not running inside a task"):
        await llm.structured("s", "u", FinalAnswer)


async def test_active_task_limit_holds_under_parallel_submits(engine: AsyncEngine) -> None:
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite has no row locks")
    repo, user = TaskRepository(engine), await add_user(engine)
    results = await asyncio.gather(
        *(repo.create(user, f"t{i}", max_active=3) for i in range(12)), return_exceptions=True
    )
    assert sum(isinstance(r, TooManyActiveTasksError) for r in results) == 9


def test_next_month() -> None:
    assert next_month(datetime(2026, 12, 23, tzinfo=UTC)) == datetime(2027, 1, 1, tzinfo=UTC)


def test_api_shows_cost(client: TestClient) -> None:
    task = client.post("/tasks", json={"task": "Write a haiku"}).json()
    cost = client.get(f"/tasks/{task['id']}").json()["cost_usd"]
    me = client.get("/me").json()
    assert cost > 0 and me["spent_usd"] == cost
    assert [m["model"] for m in me["models"]] == ["mock"]


def test_api_refuses_new_tasks_over_budget_but_allows_reject(client: TestClient) -> None:
    task = client.post("/tasks", json={"task": "Research something uncertain"}).json()
    task = client.get(f"/tasks/{task['id']}").json()
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    client.portal.call(accounts.set_budget, "ada@example.com", 0)  # type: ignore[union-attr]

    assert client.post("/tasks", json={"task": "Write a haiku"}).status_code == 402
    url, version = f"/tasks/{task['id']}/review", task["version"]
    assert client.post(url, json={"action": "approve", "version": version}).status_code == 402
    assert client.post(url, json={"action": "reject", "version": version}).status_code == 200


def test_budget_running_out_mid_task_fails_it_with_the_reason(client: TestClient) -> None:
    dispatcher = client.app.state.dispatcher  # type: ignore[attr-defined]
    dispatcher.paused = True
    task = client.post("/tasks", json={"task": "Write a haiku"}).json()
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    client.portal.call(accounts.set_budget, "ada@example.com", 1)  # type: ignore[union-attr]
    service = client.app.state.service  # type: ignore[attr-defined]
    with pytest.raises(BudgetExceededError):
        client.portal.call(service.execute, uuid.UUID(task["id"]))  # type: ignore[union-attr]
    task = client.get(f"/tasks/{task['id']}").json()
    assert task["status"] == "failed"
    assert task["error"] == "You have used up your budget for this month."
    assert task["cost_usd"] > 0  # the first call went through and is on the bill


def test_api_limits_active_tasks(client: TestClient) -> None:
    client.app.state.dispatcher.paused = True  # type: ignore[attr-defined]
    codes = [client.post("/tasks", json={"task": "Write a haiku"}).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]


def test_metrics_have_no_personal_data(client: TestClient) -> None:
    client.post("/tasks", json={"task": "Write a very private haiku"})
    text = client.get("/metrics").text
    assert 'orchestrator_task_runs_total{status="completed"}' in text
    assert "orchestrator_month_spend_usd" in text and "orchestrator_queue_depth" in text
    assert "ada@example.com" not in text and "private" not in text
