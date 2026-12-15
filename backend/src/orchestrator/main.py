from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from orchestrator import __version__
from orchestrator.agents.graph import build_graph
from orchestrator.agents.schemas import Plan
from orchestrator.config import get_settings
from orchestrator.health import http_check, postgres_check, redis_check, run_checks
from orchestrator.llm.base import AllProvidersFailedError
from orchestrator.llm.factory import build_llm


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
    app.state.llm = build_llm(settings)
    app.state.graph = build_graph(app.state.llm)
    try:
        yield
    finally:
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


class TaskIn(BaseModel):
    task: str = Field(min_length=3, max_length=4000)


class WorkerResultOut(BaseModel):
    worker: str
    instruction: str
    content: str
    confidence: float


class TaskOut(BaseModel):
    task: str
    plan: Plan
    results: list[WorkerResultOut]
    answer: str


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

    @app.post("/tasks/run", tags=["tasks"], response_model=TaskOut)
    async def run_task(body: TaskIn) -> dict[str, Any]:
        """Run a task synchronously through the supervisor graph.

        Milestone 4 replaces this with a queued endpoint; this one stays for quick demos.
        """
        try:
            state = await app.state.graph.ainvoke({"task": body.task})
        except AllProvidersFailedError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.errors) from exc
        ordered = sorted(state["results"], key=lambda r: r["index"])
        return {
            "task": body.task,
            "plan": state["plan"],
            "results": ordered,
            "answer": state["answer"],
        }

    return app


app = create_app()
