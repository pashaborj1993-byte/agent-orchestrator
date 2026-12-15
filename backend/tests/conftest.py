from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from orchestrator.agents.graph import build_graph
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM
from orchestrator.main import create_app


async def ok_check() -> None:
    return None


@asynccontextmanager
async def fake_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Replace real infrastructure with in-memory fakes."""
    app.state.checks = {"postgres": ok_check, "redis": ok_check}
    app.state.llm = FallbackLLM([MockLLM()])
    app.state.graph = build_graph(app.state.llm)
    yield


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.router.lifespan_context = fake_lifespan
    with TestClient(app) as c:
        yield c
