import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from orchestrator.store.models import Base, Task


class StaleVersionError(Exception):
    """The row changed since the caller read it (optimistic concurrency conflict)."""


class TaskNotFoundError(Exception):
    pass


class TaskRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._session = async_sessionmaker(engine, expire_on_commit=False)

    async def create_schema(self) -> None:
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def create(self, task: str) -> Task:
        async with self._session() as s, s.begin():
            row = Task(task=task)
            s.add(row)
        return row

    async def get(self, task_id: uuid.UUID) -> Task:
        async with self._session() as s:
            row = await s.get(Task, task_id)
        if row is None:
            raise TaskNotFoundError(str(task_id))
        return row

    async def list(self, limit: int = 50, before: datetime | None = None) -> list[Task]:
        """Newest first, keyset-paginated by created_at (stable under concurrent inserts)."""
        stmt = select(Task).order_by(Task.created_at.desc()).limit(limit)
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
