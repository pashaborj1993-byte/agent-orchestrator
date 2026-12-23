"""Task lifecycle. Every state change goes through here, so it is the one place that
enforces valid transitions and publishes events.

    queued -> running -> completed
                      -> failed
                      -> awaiting_human -> (review) -> queued -> running -> ...
    queued | awaiting_human -> cancelled
"""

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.types import Command

from orchestrator import metrics
from orchestrator.events import EventBus
from orchestrator.memory.store import MemoryStore
from orchestrator.runctx import Run, running
from orchestrator.store.models import Task, TaskStatus
from orchestrator.store.repository import StaleVersionError, TaskRepository
from orchestrator.usage import BudgetExceededError

log = logging.getLogger(__name__)

MAX_ATTEMPTS_AFTER_CRASH = 3


class InvalidTransitionError(Exception):
    def __init__(self, task: Task, wanted: str) -> None:
        self.task = task
        super().__init__(f"cannot {wanted} a task that is {task.status}")


def task_event(kind: str, task: Task, **extra: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "user_id": str(task.user_id),
        "task_id": str(task.id),
        "status": task.status,
        "version": task.version,
        **extra,
    }


class TaskService:
    def __init__(
        self,
        repo: TaskRepository,
        graph: Any,
        memory: MemoryStore | None,
        events: EventBus,
        timeout_s: float = 300,
        max_active: int | None = None,
    ) -> None:
        self.repo, self.graph, self.memory, self.events = repo, graph, memory, events
        self.timeout_s, self.max_active = timeout_s, max_active

    # -- commands from the API -------------------------------------------------------

    async def submit(self, user_id: uuid.UUID, text: str) -> Task:
        """Raises TooManyActiveTasksError if the user already has the maximum running."""
        task = await self.repo.create(user_id, text, self.max_active)
        await self.events.publish(task_event("created", task, task_text=text))
        return task

    async def review(
        self,
        user_id: uuid.UUID,
        task_id: uuid.UUID,
        version: int,
        action: str,
        feedback: str | None,
    ) -> Task:
        """Record a human decision. Raises StaleVersionError if the client is out of date."""
        task = await self.repo.get(task_id, user_id)
        if task.status != TaskStatus.AWAITING_HUMAN:
            raise InvalidTransitionError(task, "review")
        escalation = {
            **(task.escalation or {}),
            "decision": {"action": action, "feedback": feedback},
        }
        task = await self.repo.update(
            task_id, expected_version=version, status=TaskStatus.QUEUED, escalation=escalation
        )
        await self.events.publish(task_event("reviewed", task, action=action))
        return task

    async def cancel(self, user_id: uuid.UUID, task_id: uuid.UUID, version: int) -> Task:
        task = await self.repo.get(task_id, user_id)
        if task.status not in (TaskStatus.QUEUED, TaskStatus.AWAITING_HUMAN):
            raise InvalidTransitionError(task, "cancel")
        task = await self.repo.update(
            task_id, expected_version=version, status=TaskStatus.CANCELLED
        )
        await self.events.publish(task_event("cancelled", task))
        await self._forget_run(task_id)
        return task

    # -- execution (runs on a worker) ------------------------------------------------

    async def execute(self, task_id: uuid.UUID) -> Task:
        """Run or resume a queued task. Safe to call twice: only one caller wins the
        queued -> running compare-and-set, so a redelivered message is a no-op."""
        task = await self.repo.get(task_id)
        if task.status != TaskStatus.QUEUED or task.user_id is None:
            log.info("skip %s: status is %s", task_id, task.status)
            return task
        try:
            task = await self.repo.update(
                task_id,
                expected_version=task.version,
                status=TaskStatus.RUNNING,
                error=None,
                attempts=task.attempts + 1,
            )
        except StaleVersionError:
            log.info("skip %s: another worker took it", task_id)
            return await self.repo.get(task_id)
        assert task.user_id is not None
        with running(Run(user_id=task.user_id, task_id=task_id)):
            await self.events.publish(task_event("started", task))
            start = time.monotonic()
            try:
                async with asyncio.timeout(self.timeout_s):
                    snapshot = await self._run_graph(task)
            except Exception as exc:
                error = (
                    f"Timed out after {self.timeout_s:.0f} seconds."
                    if isinstance(exc, TimeoutError)
                    else str(exc)
                    if isinstance(exc, BudgetExceededError)
                    else f"{type(exc).__name__}: {exc}"
                )
                task = await self.repo.update(task_id, status=TaskStatus.FAILED, error=error[:2000])
                metrics.TASKS.labels("failed").inc()
                await self.events.publish(task_event("failed", task, error=task.error))
                raise
            finally:
                metrics.TASK_SECONDS.observe(time.monotonic() - start)
            task = await self._record_outcome(task_id, snapshot)
            metrics.TASKS.labels(task.status).inc()
            return task

    async def _run_graph(self, task: Task) -> Any:
        """Start the graph, or continue it from its last checkpoint if an earlier run got
        part of the way (human review, a retry, a crashed worker). Finished steps are not
        repeated, so they are not paid for twice."""
        config = {"configurable": {"thread_id": str(task.id)}}
        before = await self.graph.aget_state(config)
        decision = (task.escalation or {}).get("decision")
        graph_input: Any = {"task": task.task}
        if before.interrupts and decision:
            graph_input = Command(resume=decision)
        elif before.next:
            graph_input = None
        async for update in self.graph.astream(graph_input, config, stream_mode="updates"):
            for node in update:
                if node != "__interrupt__":
                    await self.events.publish(task_event("progress", task, node=node))
        return await self.graph.aget_state(config)

    async def recover_stuck(self, *, include_queued: bool) -> list[uuid.UUID]:
        """Find tasks that were lost, and return the ids to put on the queue again.

        A worker that is killed leaves its task `running`. If Redis loses a message, the task
        stays `queued`; that is only checked when the queue is empty (`include_queued`), since
        otherwise the task is probably just waiting. Putting a task on the queue twice is
        harmless: only one worker can claim it.
        """
        now = datetime.now(UTC)
        ids: list[uuid.UUID] = []
        for task in await self.repo.stuck(
            TaskStatus.RUNNING, now - timedelta(seconds=self.timeout_s + 60)
        ):
            retry = task.attempts < MAX_ATTEMPTS_AFTER_CRASH
            try:
                task = await self.repo.update(
                    task.id,
                    expected_version=task.version,
                    status=TaskStatus.QUEUED if retry else TaskStatus.FAILED,
                    error=None if retry else "The worker stopped unexpectedly, several times.",
                )
            except StaleVersionError:
                continue  # it moved on, or another API process got here first
            metrics.TASKS_RECOVERED.labels("running").inc()
            await self.events.publish(task_event("retrying" if retry else "failed", task))
            if retry:
                ids.append(task.id)
        if include_queued:
            lost = await self.repo.stuck(TaskStatus.QUEUED, now - timedelta(seconds=120))
            metrics.TASKS_RECOVERED.labels("queued").inc(len(lost))
            ids += [t.id for t in lost]
        return ids

    async def requeue_for_retry(self, task_id: uuid.UUID) -> None:
        """After a transient failure: put the task back so the retry can claim it."""
        task = await self.repo.get(task_id)
        if task.status in (TaskStatus.FAILED, TaskStatus.RUNNING):
            task = await self.repo.update(task_id, status=TaskStatus.QUEUED)
            await self.events.publish(task_event("retrying", task))

    async def _record_outcome(self, task_id: uuid.UUID, snapshot: Any) -> Task:
        values = snapshot.values
        results = sorted(values.get("results", []), key=lambda r: r["index"])
        plan = values.get("plan")

        if snapshot.interrupts:
            task = await self.repo.update(
                task_id,
                status=TaskStatus.AWAITING_HUMAN,
                plan=plan,
                results=results,
                escalation=snapshot.interrupts[0].value,
            )
            await self.events.publish(task_event("escalated", task))
            return task

        if values.get("human", {}).get("action") == "reject":
            task = await self.repo.update(
                task_id, status=TaskStatus.CANCELLED, plan=plan, results=results
            )
            await self.events.publish(task_event("cancelled", task))
            await self._forget_run(task_id)
            return task

        task = await self.repo.update(
            task_id,
            status=TaskStatus.COMPLETED,
            plan=plan,
            results=results,
            answer=values["answer"],
        )
        await self.events.publish(task_event("completed", task))
        await self._remember(task)
        await self._forget_run(task_id)
        return task

    async def _forget_run(self, task_id: uuid.UUID) -> None:
        """The checkpoints of a finished task are never read again and take a lot of space."""
        try:
            await self.graph.checkpointer.adelete_thread(str(task_id))
        except Exception:
            log.exception("could not delete the checkpoints of task %s", task_id)

    async def _remember(self, task: Task) -> None:
        """Best effort: a memory outage must not fail a finished task."""
        if self.memory is None or not task.answer or task.user_id is None:
            return
        try:
            await self.memory.add(
                task.user_id, str(task.id), f"Task: {task.task}\nAnswer: {task.answer[:2000]}"
            )
        except Exception:
            log.exception("could not store task %s in memory", task.id)
