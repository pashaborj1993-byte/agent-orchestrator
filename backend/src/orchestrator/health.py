"""Dependency checks used by the readiness probe.

Each check returns None when healthy, or a short error string. Checks run
concurrently with a timeout so one hung dependency can't stall the probe.
"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

Check = Callable[[], Awaitable[None]]


def postgres_check(engine: AsyncEngine) -> Check:
    async def check() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    return check


def redis_check(client: Redis) -> Check:
    async def check() -> None:
        await client.ping()

    return check


def http_check(client: httpx.AsyncClient, url: str) -> Check:
    async def check() -> None:
        resp = await client.get(url)
        resp.raise_for_status()

    return check


async def run_checks(checks: dict[str, Check], timeout_s: float) -> dict[str, str]:
    async def one(check: Check) -> str:
        try:
            await asyncio.wait_for(check(), timeout=timeout_s)
        except TimeoutError:
            return "timeout"
        except Exception as exc:  # noqa: BLE001 - report any failure as unhealthy
            return f"error: {type(exc).__name__}"
        return "ok"

    names = list(checks)
    results = await asyncio.gather(*(one(checks[n]) for n in names))
    return dict(zip(names, results, strict=True))
