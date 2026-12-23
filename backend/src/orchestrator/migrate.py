"""Database upgrades (Alembic), run once per release by `python -m orchestrator.cli migrate`."""

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import Connection, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

log = logging.getLogger(__name__)
LOCK_ID = 7_201_944  # any fixed number: two upgrades at once wait for each other


class SchemaOutdatedError(RuntimeError):
    pass


def alembic_config(conn: Connection | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.attributes["connection"] = conn
    return cfg


def upgrade(conn: Connection, revision: str = "head") -> None:
    cfg = alembic_config(conn)
    tables = set(inspect(conn).get_table_names())
    if "tasks" in tables and "alembic_version" not in tables:
        log.info("found a database from version 0.1; marking it as revision 0001")
        command.stamp(cfg, "0001")
    command.upgrade(cfg, revision)


async def migrate(engine: AsyncEngine, database_url: str) -> None:
    """One transaction: if a step fails, the database is left as it was."""
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": LOCK_ID})
        await conn.run_sync(upgrade)
    # LangGraph keeps its paused-run tables up to date itself.
    async with AsyncPostgresSaver.from_conn_string(psycopg_url(database_url)) as saver:
        await saver.setup()


def psycopg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://")


def _verify(conn: Connection) -> None:
    current = MigrationContext.configure(conn).get_current_revision()
    script = ScriptDirectory.from_config(alembic_config())
    head = script.get_current_head()
    if current == head:
        return
    try:
        known = current is not None and script.get_revision(current) is not None
    except CommandError:
        known = False
    if current is None or known:
        raise SchemaOutdatedError(
            f"The database is at revision {current}, this version needs {head}. "
            "Run: python -m orchestrator.cli migrate"
        )
    # A newer release upgraded it and this older code is still running, or was rolled back to.
    log.warning("database revision %s is newer than this version (%s)", current, head)


async def verify_schema(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await conn.run_sync(_verify)
