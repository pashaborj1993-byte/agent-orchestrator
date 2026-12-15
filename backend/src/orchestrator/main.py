import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from orchestrator import __version__
from orchestrator.agents.graph import AgentDeps, build_graph
from orchestrator.config import get_settings
from orchestrator.deps import build_chroma, build_embedder, build_tools
from orchestrator.health import http_check, postgres_check, redis_check, run_checks
from orchestrator.llm.base import AllProvidersFailedError
from orchestrator.llm.factory import build_llm
from orchestrator.service import TaskService
from orchestrator.store.repository import TaskNotFoundError, TaskRepository


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_size=10, max_overflow=20)
    redis = Redis.from_url(settings.redis_url)
    http = httpx.AsyncClient(timeout=settings.dependency_timeout_s)
    tool_http = httpx.AsyncClient(timeout=15)
    app.state.checks = {
        "postgres": postgres_check(engine),
        "redis": redis_check(redis),
        "chromadb": http_check(http, f"{settings.chroma_url}/api/v2/heartbeat"),
    }
    repo = TaskRepository(engine)
    await repo.create_schema()
    memory = await build_chroma(settings, build_embedder(settings))
    deps = AgentDeps(
        llm=build_llm(settings), tools=build_tools(settings, tool_http, memory), memory=memory
    )
    app.state.service = TaskService(repo, build_graph(deps), memory)
    try:
        yield
    finally:
        await tool_http.aclose()
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


class TaskIn(BaseModel):
    task: str = Field(min_length=3, max_length=4000)


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task: str
    status: str
    plan: dict[str, Any] | None
    results: list[dict[str, Any]]
    answer: str | None
    error: str | None
    version: int
    created_at: datetime
    updated_at: datetime


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Orchestrator", version=__version__, lifespan=lifespan)

    def service() -> TaskService:
        svc: TaskService = app.state.service
        return svc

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
    async def run_task(body: TaskIn) -> Any:
        """Store a task, run it through the agents and wait for the answer.

        Milestone 4 adds a queued endpoint; this one stays for quick demos.
        """
        svc = service()
        record = await svc.repo.create(body.task)
        try:
            return await svc.run(record.id)
        except AllProvidersFailedError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.errors) from exc

    @app.get("/tasks/{task_id}", tags=["tasks"], response_model=TaskOut)
    async def get_task(task_id: uuid.UUID) -> Any:
        try:
            return await service().repo.get(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "task not found") from exc

    @app.get("/tasks", tags=["tasks"], response_model=list[TaskOut])
    async def list_tasks(
        limit: int = Query(50, ge=1, le=200), before: datetime | None = None
    ) -> Any:
        """Newest first. Pass the last item's `created_at` as `before` for the next page."""
        return await service().repo.list(limit=limit, before=before)

    return app


app = create_app()
