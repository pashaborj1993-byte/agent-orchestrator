import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import datetime
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from orchestrator import __version__
from orchestrator.config import get_settings
from orchestrator.dispatch import CeleryDispatcher, Dispatcher, QueueFullError
from orchestrator.events import SlowConsumerError
from orchestrator.health import http_check, postgres_check, redis_check, run_checks
from orchestrator.llm.base import AllProvidersFailedError
from orchestrator.recovery import sweep_forever
from orchestrator.runtime import build_runtime
from orchestrator.service import InvalidTransitionError, TaskService
from orchestrator.store.repository import StaleVersionError, TaskNotFoundError


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    async with AsyncExitStack() as stack:
        # The API never runs the graph except for /tasks/run, so its checkpoint pool is tiny.
        rt = await build_runtime(settings, stack, pool_size=10, checkpoint_pool_size=2)
        http = await stack.enter_async_context(
            httpx.AsyncClient(timeout=settings.dependency_timeout_s)
        )
        app.state.checks = {
            "postgres": postgres_check(rt.engine),
            "redis": redis_check(rt.redis),
            "chromadb": http_check(http, f"{settings.chroma_url}/api/v2/heartbeat"),
        }
        app.state.service = rt.service
        app.state.dispatcher = CeleryDispatcher(rt.redis, settings.max_queue_depth)
        sweeper = asyncio.create_task(
            sweep_forever(rt.service, app.state.dispatcher, settings.sweep_interval_s)
        )
        yield
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper


class TaskIn(BaseModel):
    task: str = Field(min_length=3, max_length=4000)


class ReviewIn(BaseModel):
    action: Literal["approve", "revise", "reject"]
    feedback: str | None = Field(default=None, max_length=4000)
    version: int = Field(description="The task version the reviewer saw.")


class VersionIn(BaseModel):
    version: int


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task: str
    status: str
    plan: dict[str, Any] | None
    results: list[dict[str, Any]]
    answer: str | None
    error: str | None
    escalation: dict[str, Any] | None
    attempts: int
    version: int
    created_at: datetime
    updated_at: datetime


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Orchestrator", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://localhost:3000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def service() -> TaskService:
        svc: TaskService = app.state.service
        return svc

    def dispatcher() -> Dispatcher:
        d: Dispatcher = app.state.dispatcher
        return d

    async def conflict(task_id: uuid.UUID, message: str) -> JSONResponse:
        """409 with the current task, so an optimistic client can roll back to the truth."""
        current = await service().repo.get(task_id)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": message,
                "task": TaskOut.model_validate(current).model_dump(mode="json"),
            },
        )

    @app.exception_handler(OperationalError)
    @app.exception_handler(SATimeoutError)
    async def db_overloaded(_: Request, __: Exception) -> JSONResponse:
        """Database out of connections or unreachable: tell clients to back off, not 500."""
        return JSONResponse(
            status_code=503, content={"detail": "database busy"}, headers={"Retry-After": "2"}
        )

    @app.exception_handler(TaskNotFoundError)
    async def not_found(_: Request, __: TaskNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "task not found"})

    # -- health ----------------------------------------------------------------------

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

    # -- tasks -------------------------------------------------------------------------

    @app.post(
        "/tasks",
        tags=["tasks"],
        response_model=TaskOut,
        status_code=status.HTTP_202_ACCEPTED,
        responses={429: {"description": "Queue full, retry later"}},
    )
    async def submit(body: TaskIn) -> Any:
        """Queue a task for the workers and return at once (202)."""
        try:
            await dispatcher().check_capacity()
        except QueueFullError as exc:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "queue is full", headers={"Retry-After": "5"}
            ) from exc
        task = await service().submit(body.task)
        await service().dispatch(task.id, dispatcher())
        return task

    @app.post("/tasks/run", tags=["tasks"], response_model=TaskOut)
    async def run_now(body: TaskIn) -> Any:
        """Run a task inside this request, skipping the queue. For demos and debugging."""
        svc = service()
        task = await svc.submit(body.task)
        try:
            return await svc.execute(task.id)
        except AllProvidersFailedError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.errors) from exc

    @app.get("/tasks/{task_id}", tags=["tasks"], response_model=TaskOut)
    async def get_task(task_id: uuid.UUID) -> Any:
        return await service().repo.get(task_id)

    @app.get("/tasks", tags=["tasks"], response_model=list[TaskOut])
    async def list_tasks(
        limit: int = Query(50, ge=1, le=200), before: datetime | None = None
    ) -> Any:
        """Newest first. Pass the last item's `created_at` as `before` for the next page."""
        return await service().repo.list(limit=limit, before=before)

    @app.post(
        "/tasks/{task_id}/review",
        tags=["tasks"],
        response_model=TaskOut,
        responses={409: {"description": "Stale version or wrong status; body has the task"}},
    )
    async def review(task_id: uuid.UUID, body: ReviewIn) -> Any:
        """Approve, revise (with feedback) or reject a task that is awaiting a human."""
        try:
            task = await service().review(task_id, body.version, body.action, body.feedback)
        except StaleVersionError:
            return await conflict(task_id, "task changed since you loaded it")
        except InvalidTransitionError as exc:
            return await conflict(task_id, str(exc))
        await service().dispatch(task.id, dispatcher())
        return task

    @app.post("/tasks/{task_id}/cancel", tags=["tasks"], response_model=TaskOut)
    async def cancel(task_id: uuid.UUID, body: VersionIn) -> Any:
        try:
            return await service().cancel(task_id, body.version)
        except StaleVersionError:
            return await conflict(task_id, "task changed since you loaded it")
        except InvalidTransitionError as exc:
            return await conflict(task_id, str(exc))

    @app.get("/queue", tags=["ops"])
    async def queue() -> dict[str, int]:
        return {"depth": await dispatcher().depth(), "max": get_settings().max_queue_depth}

    @app.get("/events", tags=["tasks"])
    async def events(request: Request) -> StreamingResponse:
        """Server-sent events for every task change. Works across API replicas (Redis)."""

        async def stream() -> AsyncIterator[str]:
            events = service().events.subscribe()
            next_event = asyncio.ensure_future(anext(events))
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    done, _ = await asyncio.wait({next_event}, timeout=15)
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    try:
                        event = next_event.result()
                    except SlowConsumerError:
                        return  # fell too far behind; the browser reconnects and refetches
                    yield f"event: task\ndata: {json.dumps(event, default=str)}\n\n"
                    next_event = asyncio.ensure_future(anext(events))
            finally:
                next_event.cancel()
                with suppress(BaseException):
                    await next_event
                await events.aclose()  # type: ignore[attr-defined]

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()
