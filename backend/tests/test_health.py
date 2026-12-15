import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from orchestrator.health import run_checks
from orchestrator.main import create_app


async def _ok() -> None:
    return None


async def _boom() -> None:
    raise ConnectionError("down")


async def _hang() -> None:
    await asyncio.sleep(10)


@pytest.fixture
def client() -> TestClient:
    app = create_app()
    # Skip the real lifespan; inject fake dependency checks instead.
    app.router.lifespan_context = _no_lifespan
    return TestClient(app)


@asynccontextmanager
async def _no_lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.checks = {"postgres": _ok, "redis": _ok}
    yield


def test_live(client: TestClient) -> None:
    with client:
        resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ready_all_ok(client: TestClient) -> None:
    with client:
        resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


def test_ready_degraded(client: TestClient) -> None:
    with client:
        client.app.state.checks["redis"] = _boom  # type: ignore[attr-defined]
        resp = client.get("/health/ready")
    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"] == "error: ConnectionError"


async def test_run_checks_times_out_hung_dependency() -> None:
    results = await run_checks({"slow": _hang, "fast": _ok}, timeout_s=0.05)
    assert results == {"slow": "timeout", "fast": "ok"}
