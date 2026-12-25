import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from orchestrator.store.models import Task, TaskStatus, User, now

ACTIVE = (TaskStatus.QUEUED, TaskStatus.RUNNING)


class StaleVersionError(Exception):
    """The row changed since the caller read it (optimistic concurrency conflict)."""


class TaskNotFoundError(Exception):
    pass


class TooManyActiveTasksError(Exception):
    def __init__(self, limit: int) -> None:
        super().__init__(
            f"You already have {limit} tasks queued or running. Wait for one to finish."
        )


class TaskRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session = async_sessionmaker(engine, expire_on_commit=False)

    async def create(self, user_id: uuid.UUID, task: str, max_active: int | None = None) -> Task:
        async with self._session() as s, s.begin():
            if max_active is not None:
                # Lock the user row so parallel submits can't all pass the count.
                await s.execute(select(User.id).where(User.id == user_id).with_for_update())
                active = await s.scalar(
                    select(func.count())
                    .select_from(Task)
                    .where(Task.user_id == user_id, Task.status.in_(ACTIVE))
                )
                if (active or 0) >= max_active:
                    raise TooManyActiveTasksError(max_active)
            row = Task(user_id=user_id, task=task)
            s.add(row)
        return row

    async def get(self, task_id: uuid.UUID, user_id: uuid.UUID | None = None) -> Task:
        """With `user_id`, someone else's task looks exactly like a missing one."""
        async with self._session() as s:
            row = await s.get(Task, task_id)
        if row is None or (user_id is not None and row.user_id != user_id):
            raise TaskNotFoundError(str(task_id))
        return row

    async def list(
        self, user_id: uuid.UUID, limit: int = 50, before: datetime | None = None
    ) -> list[Task]:
        """Newest first, keyset-paginated by created_at (stable under concurrent inserts)."""
        stmt = (
            select(Task)
            .where(Task.user_id == user_id)
            .order_by(Task.created_at.desc())
            .limit(limit)
        )
        if before is not None:
            stmt = stmt.where(Task.created_at < before)
        async with self._session() as s:
            return list((await s.scalars(stmt)).all())

    async def update(
        self, task_id: uuid.UUID, *, expected_version: int | None = None, **fields: Any
    ) -> Task:
        """Atomic compare-and-set update. Bumps `version`."""
        stmt = (
            update(Task)
            .where(Task.id == task_id)
            .values(**fields, version=Task.version + 1)
            .returning(Task)
        )
        if expected_version is not None:
            stmt = stmt.where(Task.version == expected_version)
        async with self._session() as s, s.begin():
            row = (await s.scalars(stmt)).one_or_none()
        if row is None:
            await self.get(task_id)  # raises TaskNotFoundError if missing
            raise StaleVersionError(str(task_id))
        return row

    # -- runs and recovery -------------------------------------------------------------

    async def finish_run(self, run: Task, **fields: Any) -> Task | None:
        """Write a run's outcome. Returns None, writing nothing, if `run` is no longer the
        current run of the task (its lease expired and the task was given to another worker)."""
        stmt = (
            update(Task)
            .where(self._is_current(run))
            .values(**fields, lease_until=None, version=Task.version + 1)
            .returning(Task)
        )
        async with self._session() as s, s.begin():
            return (await s.scalars(stmt)).one_or_none()

    async def renew_lease(self, run: Task, lease_s: float) -> bool:
        """False if the run lost the task. Doesn't bump `version`: nothing a client sees changed."""
        stmt = (
            update(Task)
            .where(self._is_current(run))
            .values(lease_until=now(lease_s))
            .returning(Task.id)
        )
        async with self._session() as s, s.begin():
            return (await s.scalars(stmt)).one_or_none() is not None

    @staticmethod
    def _is_current(run: Task) -> Any:
        return and_(
            Task.id == run.id, Task.status == TaskStatus.RUNNING, Task.attempts == run.attempts
        )

    async def mark_dispatched(self, task_id: uuid.UUID) -> None:
        async with self._session() as s, s.begin():
            await s.execute(update(Task).where(Task.id == task_id).values(dispatched_at=now()))

    async def expired_runs(self, limit: int = 100) -> Sequence[Task]:
        """Running tasks whose worker stopped renewing the lease. A worker from before leases
        existed (during an upgrade) leaves it empty; it gets ten minutes."""
        silent = or_(
            Task.lease_until < now(),
            and_(Task.lease_until.is_(None), Task.updated_at < now(-600)),
        )
        stmt = (
            select(Task)
            .where(Task.status == TaskStatus.RUNNING, Task.user_id.is_not(None), silent)
            .order_by(Task.created_at)
            .limit(limit)
        )
        async with self._session() as s:
            return (await s.scalars(stmt)).all()

    async def undelivered(
        self, grace_s: float, *, queue_empty: bool, limit: int = 100
    ) -> Sequence[Task]:
        """Queued tasks whose message was never sent. If the queue is empty, also those whose
        message was sent but is gone."""
        cutoff = now(-grace_s)
        lost = and_(Task.dispatched_at.is_(None), Task.updated_at < cutoff)
        if queue_empty:
            lost = or_(lost, Task.dispatched_at < cutoff)
        stmt = (
            select(Task)
            .where(Task.status == TaskStatus.QUEUED, Task.user_id.is_not(None), lost)
            .order_by(Task.created_at)
            .limit(limit)
        )
        async with self._session() as s:
            return (await s.scalars(stmt)).all()
