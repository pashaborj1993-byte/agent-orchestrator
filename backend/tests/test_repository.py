import asyncio

import pytest
from conftest import add_user
from sqlalchemy.ext.asyncio import AsyncEngine

from orchestrator.store.models import TaskStatus
from orchestrator.store.repository import StaleVersionError, TaskRepository


async def test_create_and_get(repo: TaskRepository, engine: AsyncEngine) -> None:
    user = await add_user(engine)
    created = await repo.create(user, "hello")
    got = await repo.get(created.id)
    assert got.task == "hello"
    assert got.status == TaskStatus.QUEUED
    assert got.version == 1


async def test_update_bumps_version(repo: TaskRepository, engine: AsyncEngine) -> None:
    user = await add_user(engine)
    t = await repo.create(user, "x")
    t2 = await repo.update(t.id, status=TaskStatus.RUNNING)
    assert t2.version == 2 and t2.status == TaskStatus.RUNNING


async def test_stale_version_is_rejected(repo: TaskRepository, engine: AsyncEngine) -> None:
    user = await add_user(engine)
    t = await repo.create(user, "x")
    await repo.update(t.id, expected_version=1, status=TaskStatus.RUNNING)
    with pytest.raises(StaleVersionError):
        await repo.update(t.id, expected_version=1, status=TaskStatus.CANCELLED)


async def test_list_is_newest_first_and_paginates(
    repo: TaskRepository, engine: AsyncEngine
) -> None:
    user = await add_user(engine)
    for i in range(5):
        await repo.create(user, f"t{i}")
        await asyncio.sleep(0.01)
    first = await repo.list(user, limit=2)
    assert [t.task for t in first] == ["t4", "t3"]
    nxt = await repo.list(user, limit=2, before=first[-1].created_at)
    assert [t.task for t in nxt] == ["t2", "t1"]
