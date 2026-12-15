import asyncio

from fastapi.testclient import TestClient

from orchestrator.health import run_checks


async def _ok() -> None:
    return None


async def _boom() -> None:
    raise ConnectionError("down")


async def _hang() -> None:
    await asyncio.sleep(10)


def test_live(client: TestClient) -> None:
    resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ready_all_ok(client: TestClient) -> None:
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}


def test_ready_degraded(client: TestClient) -> None:
    client.app.state.checks["redis"] = _boom  # type: ignore[attr-defined]
    resp = client.get("/health/ready")
    assert resp.status_code == 503
    assert resp.json()["checks"]["redis"] == "error: ConnectionError"


async def test_run_checks_times_out_hung_dependency() -> None:
    results = await run_checks({"slow": _hang, "fast": _ok}, timeout_s=0.05)
    assert results == {"slow": "timeout", "fast": "ok"}
