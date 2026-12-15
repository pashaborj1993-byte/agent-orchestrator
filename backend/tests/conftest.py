import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import create_async_engine

from orchestrator.agents.graph import AgentDeps, build_graph
from orchestrator.dispatch import QueueFullError
from orchestrator.events import InMemoryEventBus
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


def make_graph(llm: LLM | None = None) -> Any:
    return build_graph(make_deps(llm), checkpointer=InMemorySaver())


class InlineDispatcher:
    """Runs tasks right away in the API's event loop instead of on Celery."""

    def __init__(self, service: TaskService) -> None:
        self.service = service
        self.paused = False  # when True, enqueue only records (task stays queued)
        self.full = False
        self.enqueued: list[uuid.UUID] = []

    async def enqueue(self, task_id: uuid.UUID) -> None:
        self.enqueued.append(task_id)
        if not self.paused:
            await self.service.execute(task_id)

    async def depth(self) -> int:
        return 0

    async def check_capacity(self) -> None:
        if self.full:
            raise QueueFullError


@asynccontextmanager
async def fake_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Replace external infrastructure with in-process fakes."""
    engine = create_async_engine(DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    repo = TaskRepository(engine)
    await repo.create_schema()
    deps = make_deps()
    service = TaskService(
        repo, build_graph(deps, checkpointer=InMemorySaver()), deps.memory, InMemoryEventBus()
    )
    app.state.checks = {"postgres": ok_check, "redis": ok_check}
    app.state.service = service
    app.state.dispatcher = InlineDispatcher(service)
    yield
    await engine.dispose()


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.router.lifespan_context = fake_lifespan
    with TestClient(app) as c:
        yield c
