import os
import tempfile
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from orchestrator.agents.graph import AgentDeps, build_graph
from orchestrator.auth import Accounts, RateLimitedError
from orchestrator.config import get_settings
from orchestrator.dispatch import QueueFullError
from orchestrator.events import InMemoryEventBus
from orchestrator.llm.base import LLM
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM
from orchestrator.main import create_app
from orchestrator.memory.embeddings import HashEmbedder
from orchestrator.memory.store import InMemoryStore
from orchestrator.runctx import Run, running
from orchestrator.service import TaskService
from orchestrator.store.models import Base, User
from orchestrator.store.repository import TaskRepository
from orchestrator.tools.base import Tool, ToolRegistry
from orchestrator.tools.calculator import calculator
from orchestrator.tools.python_exec import run_python
from orchestrator.usage import MeteredLLM, UsageStore

# CI sets this to a real Postgres; locally tests use a temporary SQLite file.
DB_URL = os.environ.get(
    "TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tempfile.mkdtemp(prefix='orchestrator-')}/test.db"
)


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


async def fresh_engine() -> AsyncEngine:
    """An empty database with the current schema."""
    engine = create_async_engine(DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    return engine


async def add_user(engine: AsyncEngine, email: str = "user@example.com") -> uuid.UUID:
    async with async_sessionmaker(engine, expire_on_commit=False)() as s, s.begin():
        user = User(email=email, password_hash="x")
        s.add(user)
    return user.id


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    e = await fresh_engine()
    yield e
    await e.dispose()


@pytest.fixture
def repo(engine: AsyncEngine) -> TaskRepository:
    return TaskRepository(engine)


@pytest.fixture
def in_task() -> Iterator[Run]:
    """For testing agents directly: pretend to be inside some user's task."""
    run = Run(user_id=uuid.uuid4(), task_id=uuid.uuid4())
    with running(run):
        yield run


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


class CountingLimiter:
    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()

    async def hit(self, key: str, limit: int, window_s: int) -> None:
        self.hits[key] += 1
        if self.hits[key] > limit:
            raise RateLimitedError(window_s)


# The mock model costs money in tests, so that budgets can be tested.
TEST_PRICES = {"mock": (1.0, 5.0)}


@asynccontextmanager
async def fake_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Replace external infrastructure with in-process fakes."""
    engine = await fresh_engine()
    settings = get_settings()
    usage = UsageStore(
        engine, TEST_PRICES, settings.user_monthly_budget_usd, settings.total_monthly_budget_usd
    )
    deps = make_deps(MeteredLLM(FallbackLLM([MockLLM()]), usage))
    service = TaskService(
        TaskRepository(engine),
        build_graph(deps, checkpointer=InMemorySaver()),
        deps.memory,
        InMemoryEventBus(),
        max_active=settings.user_max_active_tasks,
    )
    app.state.checks = {"postgres": ok_check, "redis": ok_check}
    app.state.engine = engine
    app.state.service = service
    app.state.usage = usage
    app.state.accounts = Accounts(engine, CountingLimiter(), session_days=14)
    app.state.dispatcher = InlineDispatcher(service)
    yield
    await engine.dispose()


PASSWORD = "correct horse battery"


def sign_up(client: TestClient, email: str) -> None:
    resp = client.post("/auth/signup", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 201, resp.text


@pytest.fixture(autouse=True)
def settings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.setenv("ENABLE_INLINE_RUN", "true")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


@pytest.fixture
def anonymous() -> Iterator[TestClient]:
    app = create_app()
    app.router.lifespan_context = fake_lifespan
    with TestClient(app) as c:
        yield c


@pytest.fixture
def client(anonymous: TestClient) -> TestClient:
    """A client that is signed in as ada@example.com."""
    sign_up(anonymous, "ada@example.com")
    return anonymous
