"""Task lifecycle. Every state change goes through here, so it is the one place that
enforces valid transitions and publishes events.

    queued -> running -> completed
                      -> failed
                      -> awaiting_human -> (review) -> queued -> running -> ...
    queued | awaiting_human -> cancelled
"""

import logging
import uuid
from typing import Any

from langgraph.types import Command

from orchestrator.events import EventBus
from orchestrator.memory.store import MemoryStore
from orchestrator.store.models import Task, TaskStatus
from orchestrator.store.repository import TaskRepository

log = logging.getLogger(__name__)


class InvalidTransitionError(Exception):
    def __init__(self, task: Task, wanted: str) -> None:
        self.task = task
        super().__init__(f"cannot {wanted} a task that is {task.status}")


def task_event(kind: str, task: Task, **extra: Any) -> dict[str, Any]:
    return {
        "type": kind,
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
    ) -> None:
        self.repo, self.graph, self.memory, self.events = repo, graph, memory, events

    # -- commands from the API -------------------------------------------------------

    async def submit(self, text: str) -> Task:
        task = await self.repo.create(text)
        await self.events.publish(task_event("created", task, task_text=text))
        return task

    async def review(
        self, task_id: uuid.UUID, version: int, action: str, feedback: str | None
    ) -> Task:
        """Record a human decision. Raises StaleVersionError if the client is out of date."""
        task = await self.repo.get(task_id)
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

    async def cancel(self, task_id: uuid.UUID, version: int) -> Task:
        task = await self.repo.get(task_id)
        if task.status not in (TaskStatus.QUEUED, TaskStatus.AWAITING_HUMAN):
            raise InvalidTransitionError(task, "cancel")
        task = await self.repo.update(
            task_id, expected_version=version, status=TaskStatus.CANCELLED
        )
        await self.events.publish(task_event("cancelled", task))
        return task

    # -- execution (runs on a worker) ------------------------------------------------

    async def execute(self, task_id: uuid.UUID) -> Task:
        """Run or resume a queued task. Safe to call twice: only one caller wins the
        queued -> running compare-and-set, so a redelivered message is a no-op."""
        task = await self.repo.get(task_id)
        if task.status != TaskStatus.QUEUED:
            log.info("skip %s: status is %s", task_id, task.status)
            return task
        task = await self.repo.update(
            task_id,
            expected_version=task.version,
            status=TaskStatus.RUNNING,
            error=None,
            attempts=task.attempts + 1,
        )
        await self.events.publish(task_event("started", task))

        decision = (task.escalation or {}).get("decision")
        config = {"configurable": {"thread_id": str(task_id)}}
        graph_input: Any = Command(resume=decision) if decision else {"task": task.task}
        try:
            async for update in self.graph.astream(graph_input, config, stream_mode="updates"):
                for node in update:
                    if node != "__interrupt__":
                        await self.events.publish(task_event("progress", task, node=node))
            snapshot = await self.graph.aget_state(config)
        except Exception as exc:
            task = await self.repo.update(
                task_id, status=TaskStatus.FAILED, error=f"{type(exc).__name__}: {exc}"[:2000]
            )
            await self.events.publish(task_event("failed", task, error=task.error))
            raise
        return await self._record_outcome(task_id, snapshot)

    async def requeue_for_retry(self, task_id: uuid.UUID) -> None:
        """After a transient failure: put the task back so the retry can claim it."""
        task = await self.repo.get(task_id)
        if task.status in (TaskStatus.FAILED, TaskStatus.RUNNING):
            task = await self.repo.update(task_id, status=TaskStatus.QUEUED)
            await self.events.publish(task_event("retrying", task))

    async def _record_outcome(self, task_id: uuid.UUID, snapshot: Any) -> Task:
        values = snapshot.values
        results = sorted(values.get("results", []), key=lambda r: r["index"])
        plan = values["plan"].model_dump() if values.get("plan") else None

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
        return task

    async def _remember(self, task: Task) -> None:
        """Best effort: a memory outage must not fail a finished task."""
        if self.memory is None or not task.answer:
            return
        try:
            await self.memory.add(
                str(task.id),
                f"Task: {task.task}\nAnswer: {task.answer[:2000]}",
                {"task_id": str(task.id)},
            )
        except Exception:
            log.exception("could not store task %s in memory", task.id)
