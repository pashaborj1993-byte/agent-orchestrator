"""What happens when a worker dies, a message is lost, or a provider fails half-way.

A crash is simulated by running `execute` in a task and abandoning it: nothing after the
kill gets a chance to write to the database, exactly like a SIGKILL.
"""

import asyncio
import uuid
from typing import Any

import pytest
from conftest import add_user, make_graph
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

from orchestrator.events import InMemoryEventBus
from orchestrator.llm.base import AllProvidersFailedError, T
from orchestrator.llm.mock import MockLLM
from orchestrator.recovery import sweep
from orchestrator.service import TaskService
from orchestrator.store.models import Task, TaskStatus, now
from orchestrator.store.repository import TaskRepository

TWO_PARTS = "Research Redis queues and write Python code for one"


class ScriptedLLM(MockLLM):
    """Counts calls per schema, and can hang or fail when the final answer is written."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.on_answer = "ok"
        self.answering = asyncio.Event()

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        self.calls.append(schema.__name__)
        if schema.__name__ == "FinalAnswer":
            self.answering.set()
            if self.on_answer == "hang":
                await asyncio.Event().wait()
            if self.on_answer == "fail":
                raise AllProvidersFailedError({"mock": "down"})
        return await super().structured(system, user, schema)


class Queue:
    """A queue that can lose its connection."""

    def __init__(self) -> None:
        self.sent: list[uuid.UUID] = []
        self.down = False

    async def enqueue(self, task_id: uuid.UUID) -> None:
        if self.down:
            raise ConnectionError("redis is down")
        self.sent.append(task_id)

    async def depth(self) -> int:
        return len(self.sent)

    async def check_capacity(self) -> None:
        return None


@pytest.fixture
async def user(engine: AsyncEngine) -> uuid.UUID:
    return await add_user(engine)


def make_service(repo: TaskRepository, llm: MockLLM, **kw: Any) -> TaskService:
    return TaskService(repo, make_graph(llm), None, InMemoryEventBus(), **kw)


async def crash_while_answering(svc: TaskService, llm: ScriptedLLM, task_id: uuid.UUID) -> None:
    llm.on_answer = "hang"
    run = asyncio.create_task(svc.execute(task_id))
    await asyncio.wait_for(llm.answering.wait(), 5)
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    llm.on_answer = "ok"
    llm.answering.clear()


async def age(repo: TaskRepository, task_id: uuid.UUID, **fields: Any) -> None:
    """Rewrite timestamps without going through the repository's rules."""
    async with repo._session() as s, s.begin():
        await s.execute(update(Task).where(Task.id == task_id).values(**fields))


async def expire_lease(repo: TaskRepository, task_id: uuid.UUID) -> None:
    await age(repo, task_id, lease_until=now(-1))


async def test_crashed_run_is_recovered_and_finishes(repo: TaskRepository, user: uuid.UUID) -> None:
    llm, queue = ScriptedLLM(), Queue()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    await crash_while_answering(svc, llm, task.id)
    assert (await repo.get(task.id)).status == TaskStatus.RUNNING

    # The broker redelivers at once, but the lease is still live: nobody may take over yet.
    assert (await svc.execute(task.id)).status == TaskStatus.RUNNING
    assert (await sweep(svc, queue)) == 0

    await expire_lease(repo, task.id)
    assert (await sweep(svc, queue)) == 1
    assert queue.sent == [task.id]
    done = await svc.execute(task.id)
    assert done.status == TaskStatus.COMPLETED and done.answer
    assert (done.attempts, done.recoveries) == (2, 1)


async def test_recovered_run_continues_from_its_checkpoint(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    await crash_while_answering(svc, llm, task.id)
    before = list(llm.calls)
    await expire_lease(repo, task.id)
    await sweep(svc, Queue())
    done = await svc.execute(task.id)

    # Only the step that was cut off runs again: planning and the workers are not paid twice,
    # and their results are not stored twice.
    assert llm.calls[len(before) :] == ["FinalAnswer"]
    assert done.plan is not None
    assert [r["index"] for r in done.results] == list(range(len(done.plan["subtasks"])))


async def test_retry_after_provider_failure_does_not_repeat_results(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    llm.on_answer = "fail"
    with pytest.raises(AllProvidersFailedError):
        await svc.execute(task.id)
    llm.on_answer = "ok"
    await svc.requeue_for_retry(task.id)
    done = await svc.execute(task.id)
    assert done.plan is not None
    assert [r["index"] for r in done.results] == list(range(len(done.plan["subtasks"])))


async def test_crash_after_the_answer_was_checkpointed_only_records_it(
    repo: TaskRepository, user: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)

    async def killed(*_: Any) -> Task:
        raise asyncio.CancelledError

    with monkeypatch.context() as m:
        m.setattr(svc, "_record_outcome", killed)
        with pytest.raises(asyncio.CancelledError):
            await svc.execute(task.id)
    calls = len(llm.calls)
    await expire_lease(repo, task.id)
    await sweep(svc, Queue())
    assert (await svc.execute(task.id)).status == TaskStatus.COMPLETED
    assert len(llm.calls) == calls


async def test_crash_after_human_review_keeps_the_decision(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, "Research something uncertain about quantum gravity")
    waiting = await svc.execute(task.id)
    assert waiting.status == TaskStatus.AWAITING_HUMAN
    await svc.review(user, task.id, waiting.version, "revise", "Use the 2024 data")
    await crash_while_answering(svc, llm, task.id)
    await expire_lease(repo, task.id)
    await sweep(svc, Queue())
    done = await svc.execute(task.id)
    assert done.status == TaskStatus.COMPLETED and "Use the 2024 data" in (done.answer or "")


async def test_slow_worker_that_lost_its_lease_cannot_overwrite(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    """A worker that froze and came back must not change a task somebody else now owns."""
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    llm.on_answer = "hang"
    frozen = asyncio.create_task(svc.execute(task.id))
    await asyncio.wait_for(llm.answering.wait(), 5)
    old = await repo.get(task.id)
    await expire_lease(repo, task.id)
    await sweep(svc, Queue())
    llm.on_answer = "ok"
    done = await svc.execute(task.id)
    assert done.status == TaskStatus.COMPLETED

    assert await repo.finish_run(old, status=TaskStatus.FAILED, error="late") is None
    assert not await repo.renew_lease(old, 60)
    assert (await repo.get(task.id)).status == TaskStatus.COMPLETED
    frozen.cancel()
    await asyncio.gather(frozen, return_exceptions=True)


async def test_running_task_keeps_its_lease_and_stops_when_it_is_taken(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm, lease_s=0.3)
    task = await svc.submit(user, TWO_PARTS)
    llm.on_answer = "hang"
    run = asyncio.create_task(svc.execute(task.id))
    await asyncio.sleep(0.9)  # three lease lengths
    assert await sweep(svc, Queue()) == 0  # still alive, so left alone
    await repo.update(task.id, status=TaskStatus.QUEUED)  # somebody takes it away
    assert (await asyncio.wait_for(run, 2)).status == TaskStatus.QUEUED


async def test_run_over_the_time_limit_fails(repo: TaskRepository, user: uuid.UUID) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm, run_timeout_s=0.2)
    task = await svc.submit(user, TWO_PARTS)
    llm.on_answer = "hang"
    done = await asyncio.wait_for(svc.execute(task.id), 5)
    assert done.status == TaskStatus.FAILED
    assert done.error and "time limit" in done.error


async def test_task_that_keeps_killing_workers_is_failed(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    llm, queue = ScriptedLLM(), Queue()
    svc = make_service(repo, llm, max_recoveries=2)
    task = await svc.submit(user, TWO_PARTS)
    for _ in range(3):
        await crash_while_answering(svc, llm, task.id)
        await expire_lease(repo, task.id)
        await sweep(svc, queue)
    failed = await repo.get(task.id)
    assert failed.status == TaskStatus.FAILED and failed.attempts == 3
    assert len(queue.sent) == 2


async def test_two_sweepers_recover_a_task_once(repo: TaskRepository, user: uuid.UUID) -> None:
    llm, queue = ScriptedLLM(), Queue()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    await crash_while_answering(svc, llm, task.id)
    await expire_lease(repo, task.id)
    expired = await repo.get(task.id)
    assert await svc.recover(expired) is not None
    assert await svc.recover(expired) is None  # the second one read the same old row
    assert (await repo.get(task.id)).recoveries == 1
    assert queue.sent == []


async def test_task_whose_message_was_never_sent_is_enqueued(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    svc, queue = make_service(repo, MockLLM()), Queue()
    task = await svc.submit(user, "Write a haiku")
    assert await sweep(svc, queue) == 0  # too fresh: the API is probably still sending it
    await age(repo, task.id, updated_at=now(-120))
    assert await sweep(svc, queue) == 1
    assert await sweep(svc, queue) == 0  # sent once, not on every pass
    assert queue.sent == [task.id]


async def test_waiting_in_a_long_queue_is_not_a_lost_message(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    svc, queue = make_service(repo, MockLLM()), Queue()
    task = await svc.submit(user, "Write a haiku")
    await svc.dispatch(task.id, queue)
    await age(repo, task.id, updated_at=now(-900), dispatched_at=now(-900))
    assert await sweep(svc, queue) == 0
    queue.sent.clear()  # Redis lost its data
    assert await sweep(svc, queue) == 1


async def test_sweep_survives_a_queue_outage(repo: TaskRepository, user: uuid.UUID) -> None:
    svc, queue = make_service(repo, MockLLM()), Queue()
    task = await svc.submit(user, "Write a haiku")
    await age(repo, task.id, updated_at=now(-120))
    queue.down = True
    assert await sweep(svc, queue) == 0
    queue.down = False
    assert await sweep(svc, queue) == 1


def test_submit_is_accepted_when_the_queue_goes_down(client: TestClient) -> None:
    queue = Queue()
    queue.down = True
    client.app.state.dispatcher = queue  # type: ignore[attr-defined]
    resp = client.post("/tasks", json={"task": "Write a haiku"})
    assert resp.status_code == 202  # stored: the sweeper sends it when the queue is back
    assert resp.json()["status"] == "queued"


async def test_event_outage_does_not_fail_a_task(repo: TaskRepository, user: uuid.UUID) -> None:
    class Broken(InMemoryEventBus):
        async def publish(self, event: dict[str, Any]) -> None:
            raise ConnectionError("redis is down")

    svc = TaskService(repo, make_graph(), None, Broken())
    task = await svc.submit(user, "Write a haiku")
    assert (await svc.execute(task.id)).status == TaskStatus.COMPLETED


async def test_two_workers_with_the_same_message(repo: TaskRepository, user: uuid.UUID) -> None:
    llm = ScriptedLLM()
    svc = make_service(repo, llm)
    task = await svc.submit(user, TWO_PARTS)
    await asyncio.gather(svc.execute(task.id), svc.execute(task.id))
    assert llm.calls.count("Plan") == 1


async def test_task_of_a_worker_from_before_leases_is_recovered(
    repo: TaskRepository, user: uuid.UUID
) -> None:
    svc, queue = make_service(repo, MockLLM()), Queue()
    task = await svc.submit(user, "Write a haiku")
    await age(repo, task.id, status=TaskStatus.RUNNING, updated_at=now(-300))
    assert await sweep(svc, queue) == 0
    await age(repo, task.id, updated_at=now(-900))
    assert await sweep(svc, queue) == 1


async def test_tasks_without_an_owner_are_left_alone(repo: TaskRepository, user: uuid.UUID) -> None:
    svc, queue = make_service(repo, MockLLM()), Queue()
    task = await svc.submit(user, "Write a haiku")
    await age(repo, task.id, user_id=None, updated_at=now(-900))
    assert await sweep(svc, queue) == 0
