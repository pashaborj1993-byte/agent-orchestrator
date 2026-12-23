import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from orchestrator.store.models import Task, TaskStatus, User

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

    async def stuck(self, status: TaskStatus, not_updated_since: datetime) -> list[Task]:
        """Tasks that have sat in `status` for too long, oldest first."""
        stmt = (
            select(Task)
            .where(
                Task.status == status,
                Task.updated_at < not_updated_since,
                Task.user_id.is_not(None),
            )
            .order_by(Task.created_at)
            .limit(100)
        )
        async with self._session() as s:
            return list((await s.scalars(stmt)).all())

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
