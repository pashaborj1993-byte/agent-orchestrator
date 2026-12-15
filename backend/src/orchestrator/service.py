import logging
import uuid
from typing import Any

from orchestrator.memory.store import MemoryStore
from orchestrator.store.models import Task, TaskStatus
from orchestrator.store.repository import TaskRepository

log = logging.getLogger(__name__)


class TaskService:
    """Runs a stored task through the agent graph and records the outcome."""

    def __init__(self, repo: TaskRepository, graph: Any, memory: MemoryStore | None) -> None:
        self.repo, self.graph, self.memory = repo, graph, memory

    async def run(self, task_id: uuid.UUID) -> Task:
        record = await self.repo.update(task_id, status=TaskStatus.RUNNING, error=None)
        try:
            state = await self.graph.ainvoke({"task": record.task})
        except Exception as exc:
            await self.repo.update(
                task_id, status=TaskStatus.FAILED, error=f"{type(exc).__name__}: {exc}"[:2000]
            )
            raise
        results = sorted(state["results"], key=lambda r: r["index"])
        record = await self.repo.update(
            task_id,
            status=TaskStatus.COMPLETED,
            plan=state["plan"].model_dump(),
            results=results,
            answer=state["answer"],
        )
        await self._remember(record)
        return record

    async def _remember(self, record: Task) -> None:
        """Best effort: a memory outage must not fail a finished task."""
        if self.memory is None or not record.answer:
            return
        try:
            await self.memory.add(
                str(record.id),
                f"Task: {record.task}\nAnswer: {record.answer[:2000]}",
                {"task_id": str(record.id)},
            )
        except Exception:
            log.exception("could not store task %s in memory", record.id)
