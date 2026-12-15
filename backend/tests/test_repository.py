import asyncio

import pytest

from orchestrator.store.models import TaskStatus
from orchestrator.store.repository import StaleVersionError, TaskRepository


async def test_create_and_get(repo: TaskRepository) -> None:
    created = await repo.create("hello")
    got = await repo.get(created.id)
    assert got.task == "hello"
    assert got.status == TaskStatus.QUEUED
    assert got.version == 1


async def test_update_bumps_version(repo: TaskRepository) -> None:
    t = await repo.create("x")
    t2 = await repo.update(t.id, status=TaskStatus.RUNNING)
    assert t2.version == 2 and t2.status == TaskStatus.RUNNING


async def test_stale_version_is_rejected(repo: TaskRepository) -> None:
    t = await repo.create("x")
    await repo.update(t.id, expected_version=1, status=TaskStatus.RUNNING)
    with pytest.raises(StaleVersionError):
        await repo.update(t.id, expected_version=1, status=TaskStatus.CANCELLED)


async def test_list_is_newest_first_and_paginates(repo: TaskRepository) -> None:
    for i in range(5):
        await repo.create(f"t{i}")
        await asyncio.sleep(0.01)
    first = await repo.list(limit=2)
    assert [t.task for t in first] == ["t4", "t3"]
    nxt = await repo.list(limit=2, before=first[-1].created_at)
    assert [t.task for t in nxt] == ["t2", "t1"]
