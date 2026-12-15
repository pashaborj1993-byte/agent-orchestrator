from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from orchestrator import __version__
from orchestrator.config import get_settings
from orchestrator.health import http_check, postgres_check, redis_check, run_checks


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_size=10, max_overflow=20)
    redis = Redis.from_url(settings.redis_url)
    http = httpx.AsyncClient(timeout=settings.dependency_timeout_s)
    app.state.checks = {
        "postgres": postgres_check(engine),
        "redis": redis_check(redis),
        "chromadb": http_check(http, f"{settings.chroma_url}/api/v2/heartbeat"),
    }
    try:
        yield
    finally:
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Orchestrator", version=__version__, lifespan=lifespan)

    @app.get("/health/live", tags=["health"])
    async def live() -> dict[str, str]:
        """Liveness: the process is up. Never touches dependencies."""
        return {"status": "ok", "version": __version__}

    @app.get("/health/ready", tags=["health"])
    async def ready(response: Response) -> dict[str, object]:
        """Readiness: every dependency answers. Returns 503 if any does not."""
        results = await run_checks(app.state.checks, get_settings().dependency_timeout_s)
        healthy = all(v == "ok" for v in results.values())
        if not healthy:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "ok" if healthy else "degraded", "checks": results}

    return app


app = create_app()
