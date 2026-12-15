import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from orchestrator.agents.graph import AgentDeps, build_graph
from orchestrator.llm.base import LLM
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM
from orchestrator.main import create_app
from orchestrator.memory.embeddings import HashEmbedder
from orchestrator.memory.store import InMemoryStore
from orchestrator.service import TaskService
from orchestrator.store.models import Base
from orchestrator.store.repository import TaskRepository
from orchestrator.tools.base import Tool, ToolRegistry
from orchestrator.tools.calculator import calculator
from orchestrator.tools.python_exec import run_python

# CI sets this to a real Postgres; locally tests use SQLite.
DB_URL = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")


async def ok_check() -> None:
    return None


async def fake_search(query: str) -> str:
    return f"- Example ({query}): a fake search result."


def fake_tools() -> ToolRegistry:
    return ToolRegistry(
        [
            Tool("calculator", "math", calculator),
            Tool("run_python", "python", run_python),
            Tool("web_search", "search", fake_search),
        ]
    )


def make_deps(llm: LLM | None = None) -> AgentDeps:
    return AgentDeps(
        llm=llm or FallbackLLM([MockLLM()]),
        tools=fake_tools(),
        memory=InMemoryStore(HashEmbedder()),
    )


@pytest.fixture
async def repo() -> AsyncIterator[TaskRepository]:
    engine = create_async_engine(DB_URL)
    r = TaskRepository(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await r.create_schema()
    yield r
    await engine.dispose()


@asynccontextmanager
async def fake_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Replace external infrastructure with in-process fakes."""
    engine = create_async_engine(DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    repo = TaskRepository(engine)
    await repo.create_schema()
    deps = make_deps()
    app.state.checks = {"postgres": ok_check, "redis": ok_check}
    app.state.service = TaskService(repo, build_graph(deps), deps.memory)
    yield
    await engine.dispose()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.router.lifespan_context = fake_lifespan
    with TestClient(app) as c:
        yield c
