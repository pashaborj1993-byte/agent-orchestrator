"""Task lifecycle. Every state change goes through here, so it is the one place that
enforces valid transitions and publishes events.

    queued -> running -> completed
                      -> failed
                      -> awaiting_human -> (review) -> queued -> running -> ...
    running -> queued   (retry, or the worker died: see recovery.py)
    queued | awaiting_human -> cancelled
"""

import asyncio
import logging
import time
import uuid
from typing import Any

from langgraph.types import Command

from orchestrator import metrics
from orchestrator.dispatch import Dispatcher
from orchestrator.events import EventBus
from orchestrator.memory.store import MemoryStore
from orchestrator.runctx import Run, running
from orchestrator.store.models import Task, TaskStatus, now
from orchestrator.store.repository import StaleVersionError, TaskRepository
from orchestrator.usage import BudgetExceededError

log = logging.getLogger(__name__)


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
        *,
        lease_s: float = 60.0,
        run_timeout_s: float = 300.0,
        max_recoveries: int = 3,
        max_active: int | None = None,
    ) -> None:
        self.repo, self.graph, self.memory, self.events = repo, graph, memory, events
        self.lease_s, self.run_timeout_s = lease_s, run_timeout_s
        self.max_recoveries, self.max_active = max_recoveries, max_active

    # -- commands from the API -------------------------------------------------------

    async def submit(self, user_id: uuid.UUID, text: str) -> Task:
        """Raises TooManyActiveTasksError if the user already has the maximum running."""
        task = await self.repo.create(user_id, text, self.max_active)
        await self._publish(task_event("created", task, task_text=text))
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
            task_id,
            expected_version=version,
            status=TaskStatus.QUEUED,
            escalation=escalation,
            dispatched_at=None,
        )
        await self._publish(task_event("reviewed", task, action=action))
        return task

    async def cancel(self, user_id: uuid.UUID, task_id: uuid.UUID, version: int) -> Task:
        task = await self.repo.get(task_id, user_id)
        if task.status not in (TaskStatus.QUEUED, TaskStatus.AWAITING_HUMAN):
            raise InvalidTransitionError(task, "cancel")
        task = await self.repo.update(
            task_id, expected_version=version, status=TaskStatus.CANCELLED
        )
        await self._publish(task_event("cancelled", task))
        await self._forget_run(task_id)
        return task

    async def dispatch(self, task_id: uuid.UUID, dispatcher: Dispatcher) -> bool:
        """Send a queued task to the workers. The row is already stored, so if the queue is down
        this is not an error for the caller: the sweeper sends it later."""
        try:
            await dispatcher.enqueue(task_id)
        except Exception:
            log.warning("could not enqueue %s; the sweeper will retry", task_id, exc_info=True)
            return False
        await self.repo.mark_dispatched(task_id)
        return True

    # -- execution (runs on a worker) ------------------------------------------------

    async def execute(self, task_id: uuid.UUID) -> Task:
        """Run or resume a queued task. Safe to call twice: only one caller wins the
        queued -> running compare-and-set, so a redelivered message is a no-op.

        The run holds a lease that it keeps renewing. If this process dies, the lease expires
        and `recover` puts the task back on the queue."""
        task = await self.repo.get(task_id)
        if task.status != TaskStatus.QUEUED or task.user_id is None:
            log.info("skip %s: status is %s", task_id, task.status)
            return task
        try:
            run = await self.repo.update(
                task_id,
                expected_version=task.version,
                status=TaskStatus.RUNNING,
                error=None,
                attempts=task.attempts + 1,
                lease_until=now(self.lease_s),
            )
        except StaleVersionError:
            log.info("skip %s: another worker claimed it first", task_id)
            return await self.repo.get(task_id)
        await self._publish(task_event("started", run))
        start = time.monotonic()
        try:
            done = await self._supervise(run)
            metrics.TASKS.labels(done.status).inc()
            return done
        except Exception:
            metrics.TASKS.labels("failed").inc()
            raise
        finally:
            metrics.TASK_SECONDS.observe(time.monotonic() - start)

    async def _supervise(self, run: Task) -> Task:
        """Run the graph until it ends, runs out of time, or loses the task."""
        assert run.user_id is not None
        with running(Run(user_id=run.user_id, task_id=run.id)):
            graph = asyncio.create_task(self._run_graph(run))
        lease = asyncio.create_task(self._hold_lease(run))
        try:
            await asyncio.wait(
                {graph, lease}, timeout=self.run_timeout_s, return_when=asyncio.FIRST_COMPLETED
            )
            if graph.done():
                return await self._record_outcome(run, graph.result())
            if lease.done():
                return await self._lost(run)
            return await self._fail(run, f"Stopped at the {self.run_timeout_s:g} s time limit.")
        except BudgetExceededError as exc:
            await self._fail(run, str(exc))
            raise
        except Exception as exc:
            await self._fail(run, f"{type(exc).__name__}: {exc}")
            raise
        finally:
            graph.cancel()
            lease.cancel()
            await asyncio.gather(graph, lease, return_exceptions=True)

    async def _run_graph(self, run: Task) -> Any:
        """Start the graph, or continue it from its last checkpoint. An earlier run of the same
        task may have crashed or failed half-way: starting over would pay for the finished
        steps again and store the workers' results twice."""
        config = {"configurable": {"thread_id": str(run.id)}}
        snapshot = await self.graph.aget_state(config)
        decision = (run.escalation or {}).get("decision")
        graph_input: Any = None  # continue where the checkpoint stopped
        if snapshot.interrupts:
            if not decision:
                return snapshot  # already waiting for a human
            graph_input = Command(resume=decision)
        elif snapshot.created_at is None:
            graph_input = {"task": run.task}  # no checkpoint: first run
        elif not snapshot.next:
            return snapshot  # already finished
        async for update in self.graph.astream(graph_input, config, stream_mode="updates"):
            for node in update:
                if node != "__interrupt__":
                    await self._publish(task_event("progress", run, node=node))
        return await self.graph.aget_state(config)

    async def _hold_lease(self, run: Task) -> None:
        """Renew the lease until cancelled. Returns only if the run lost the task."""
        while True:
            await asyncio.sleep(self.lease_s / 3)
            try:
                if not await self.repo.renew_lease(run, self.lease_s):
                    return
            except Exception:  # a short database outage: two more tries before it expires
                log.warning("could not renew the lease of %s", run.id, exc_info=True)

    async def _lost(self, run: Task) -> Task:
        log.warning("run %d of %s lost its lease; result dropped", run.attempts, run.id)
        return await self.repo.get(run.id)

    async def _fail(self, run: Task, error: str) -> Task:
        task = await self.repo.finish_run(run, status=TaskStatus.FAILED, error=error[:2000])
        if task is None:
            return await self._lost(run)
        await self._publish(task_event("failed", task, error=task.error))
        return task

    async def requeue_for_retry(self, task_id: uuid.UUID) -> None:
        """After a transient failure: put the task back so the retry can claim it."""
        task = await self.repo.get(task_id)
        if task.status == TaskStatus.FAILED:
            task = await self.repo.update(
                task_id,
                expected_version=task.version,
                status=TaskStatus.QUEUED,
                dispatched_at=None,
            )
            await self._publish(task_event("retrying", task))

    async def recover(self, run: Task) -> Task | None:
        """Take a task back from a worker that stopped renewing its lease. Returns the task if
        it should go back on the queue; None if it was given up on or someone else got there
        first."""
        give_up = run.recoveries >= self.max_recoveries
        fields: dict[str, Any] = {"status": TaskStatus.QUEUED, "dispatched_at": None}
        if give_up:
            error = f"The worker died {run.recoveries + 1} times while running this task."
            fields = {"status": TaskStatus.FAILED, "error": error}
        try:
            task = await self.repo.update(
                run.id,
                expected_version=run.version,
                lease_until=None,
                recoveries=run.recoveries + 1,
                **fields,
            )
        except StaleVersionError:
            return None
        metrics.TASKS_RECOVERED.labels("running").inc()
        log.warning("run %d of %s was abandoned, now %s", run.attempts, run.id, task.status)
        await self._publish(task_event("failed" if give_up else "retrying", task))
        return None if give_up else task

    async def _record_outcome(self, run: Task, snapshot: Any) -> Task:
        values = snapshot.values
        fields: dict[str, Any] = {
            "plan": values.get("plan"),
            "results": sorted(values.get("results", []), key=lambda r: r["index"]),
        }
        if snapshot.interrupts:
            kind = "escalated"
            fields |= {
                "status": TaskStatus.AWAITING_HUMAN,
                "escalation": snapshot.interrupts[0].value,
            }
        elif values.get("human", {}).get("action") == "reject":
            kind = "cancelled"
            fields["status"] = TaskStatus.CANCELLED
        else:
            kind = "completed"
            fields |= {"status": TaskStatus.COMPLETED, "answer": values["answer"]}

        task = await self.repo.finish_run(run, **fields)
        if task is None:
            return await self._lost(run)
        await self._publish(task_event(kind, task))
        if kind == "completed":
            await self._remember(task)
        if kind != "escalated":
            await self._forget_run(task.id)
        return task

    async def _publish(self, event: dict[str, Any]) -> None:
        """Best effort: live updates are a view of the database, not the source of truth."""
        try:
            await self.events.publish(event)
        except Exception:
            log.warning("could not publish %s event", event["type"], exc_info=True)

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
