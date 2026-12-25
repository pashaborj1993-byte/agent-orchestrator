"""Database upgrades, on a real Postgres (CI and TEST_DATABASE_URL)."""

import uuid
from collections.abc import AsyncIterator

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from conftest import DB_URL
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from orchestrator.migrate import (
    SchemaOutdatedError,
    alembic_config,
    migrate,
    upgrade,
    verify_schema,
)
from orchestrator.store.models import Base

pytestmark = pytest.mark.skipif(not DB_URL.startswith("postgresql"), reason="needs Postgres")


@pytest.fixture
async def empty() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(DB_URL)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    yield engine
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


async def test_new_database_matches_the_models(empty: AsyncEngine) -> None:
    await migrate(empty, DB_URL)
    await migrate(empty, DB_URL)  # running it again changes nothing
    await verify_schema(empty)

    def differences(conn: Connection) -> list[object]:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        diffs = compare_metadata(ctx, Base.metadata)
        return [d for d in diffs if "checkpoint" not in str(d)]  # LangGraph's own tables

    async with empty.connect() as conn:
        assert await conn.run_sync(differences) == []


async def test_upgrade_from_version_0_1_keeps_the_data(empty: AsyncEngine) -> None:
    task_id = uuid.uuid4()

    def version_0_1(conn: Connection) -> None:
        command.upgrade(alembic_config(conn), "0001")
        conn.execute(text("DROP TABLE alembic_version"))  # it had tables but no revisions
        conn.execute(
            text(
                "INSERT INTO tasks (id, task, status, results, attempts, version, created_at,"
                " updated_at) VALUES (:id, 'old', 'completed', '[]', 1, 2, now(), now())"
            ),
            {"id": task_id},
        )

    async with empty.begin() as conn:
        await conn.run_sync(version_0_1)
    with pytest.raises(SchemaOutdatedError):
        await verify_schema(empty)
    await migrate(empty, DB_URL)
    await verify_schema(empty)
    async with empty.connect() as conn:
        row = (await conn.execute(text("SELECT id, task, user_id, cost_micros FROM tasks"))).one()
    assert tuple(row) == (task_id, "old", None, 0)


async def test_downgrade(empty: AsyncEngine) -> None:
    async with empty.begin() as conn:
        await conn.run_sync(upgrade)
        await conn.run_sync(lambda c: command.downgrade(alembic_config(c), "0001"))
        await conn.run_sync(upgrade)
    await verify_schema(empty)


async def test_older_code_still_starts_on_a_newer_database(empty: AsyncEngine) -> None:
    await migrate(empty, DB_URL)
    async with empty.begin() as conn:
        await conn.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    await verify_schema(empty)  # logs a warning, so a rollback of the code works
