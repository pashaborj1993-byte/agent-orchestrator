"""Crashes, timeouts and retries: no task may be lost, stuck, or paid for twice."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import add_user, make_deps
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

from orchestrator.agents.graph import build_graph
from orchestrator.agents.schemas import FinalAnswer, Plan
from orchestrator.events import InMemoryEventBus
from orchestrator.llm.base import AllProvidersFailedError, T
from orchestrator.llm.mock import MockLLM
from orchestrator.service import TaskService
from orchestrator.store.models import Task, TaskStatus
from orchestrator.store.repository import TaskRepository


def make_service(engine: AsyncEngine, llm: Any = None, timeout_s: float = 300) -> TaskService:
    deps = make_deps(llm)
    return TaskService(
        TaskRepository(engine),
        build_graph(deps, checkpointer=InMemorySaver()),
        deps.memory,
        InMemoryEventBus(),
        timeout_s=timeout_s,
    )


async def set_age(engine: AsyncEngine, task_id: uuid.UUID, seconds: int, **fields: Any) -> None:
    old = datetime.now(UTC) - timedelta(seconds=seconds)
    async with engine.begin() as conn:
        await conn.execute(update(Task).where(Task.id == task_id).values(updated_at=old, **fields))


async def test_retry_continues_where_it_stopped(engine: AsyncEngine) -> None:
    class FailsAtTheEnd(MockLLM):
        calls: list[str] = []
        broken = True

        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            self.calls.append(schema.__name__)
            if schema is FinalAnswer and self.broken:
                raise AllProvidersFailedError({"mock": "down"})
            return await super().structured(system, user, schema)

    llm = FailsAtTheEnd()
    svc = make_service(engine, llm)
    task = await svc.submit(await add_user(engine), "Write Python code")
    with pytest.raises(AllProvidersFailedError):
        await svc.execute(task.id)
    await svc.requeue_for_retry(task.id)
    llm.broken = False
    done = await svc.execute(task.id)
    assert done.status == TaskStatus.COMPLETED
    assert llm.calls.count("Plan") == 1  # planning and the workers were not paid for again
    assert len(done.results) == 2  # and their results are not duplicated


async def test_retry_after_human_review_keeps_the_decision(engine: AsyncEngine) -> None:
    class Flaky(MockLLM):
        broken = True

        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            if schema is FinalAnswer and self.broken:
                raise AllProvidersFailedError({"mock": "down"})
            return await super().structured(system, user, schema)

    llm = Flaky()
    svc = make_service(engine, llm)
    user = await add_user(engine)
    task = await svc.submit(user, "Something uncertain")
    task = await svc.execute(task.id)
    await svc.review(user, task.id, task.version, "revise", "Use the 2024 data")
    with pytest.raises(AllProvidersFailedError):
        await svc.execute(task.id)
    await svc.requeue_for_retry(task.id)
    llm.broken = False
    done = await svc.execute(task.id)
    assert done.status == TaskStatus.COMPLETED and "Use the 2024 data" in (done.answer or "")


async def test_task_that_takes_too_long_fails_with_a_reason(engine: AsyncEngine) -> None:
    svc = make_service(engine, MockLLM(latency_s=5), timeout_s=0.1)
    task = await svc.submit(await add_user(engine), "Write a haiku")
    with pytest.raises(TimeoutError):
        await svc.execute(task.id)
    task = await svc.repo.get(task.id)
    assert task.status == TaskStatus.FAILED and "Timed out" in (task.error or "")


async def test_task_of_a_killed_worker_is_queued_again(engine: AsyncEngine) -> None:
    svc = make_service(engine)
    user = await add_user(engine)
    dead, busy = await svc.submit(user, "Write a haiku"), await svc.submit(user, "Another")
    await set_age(engine, dead.id, 1000, status=TaskStatus.RUNNING, attempts=1)
    await set_age(engine, busy.id, 30, status=TaskStatus.RUNNING, attempts=1)
    assert await svc.recover_stuck(include_queued=False) == [dead.id]
    assert await svc.recover_stuck(include_queued=False) == []  # only once
    assert (await svc.execute(dead.id)).status == TaskStatus.COMPLETED


async def test_task_that_keeps_killing_workers_is_given_up(engine: AsyncEngine) -> None:
    svc = make_service(engine)
    task = await svc.submit(await add_user(engine), "Write a haiku")
    await set_age(engine, task.id, 1000, status=TaskStatus.RUNNING, attempts=3)
    assert await svc.recover_stuck(include_queued=False) == []
    assert (await svc.repo.get(task.id)).status == TaskStatus.FAILED


async def test_lost_queue_message_is_sent_again(engine: AsyncEngine) -> None:
    svc = make_service(engine)
    task = await svc.submit(await add_user(engine), "Write a haiku")
    assert await svc.recover_stuck(include_queued=True) == []  # too new to be lost
    await set_age(engine, task.id, 500)
    assert await svc.recover_stuck(include_queued=False) == []
    assert await svc.recover_stuck(include_queued=True) == [task.id]


async def test_two_workers_with_the_same_message(engine: AsyncEngine) -> None:
    class CountsPlans(MockLLM):
        plans = 0

        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            self.plans += schema is Plan
            return await super().structured(system, user, schema)

    llm = CountsPlans()
    svc = make_service(engine, llm)
    task = await svc.submit(await add_user(engine), "Write a haiku")
    await asyncio.gather(svc.execute(task.id), svc.execute(task.id))
    assert llm.plans == 1
