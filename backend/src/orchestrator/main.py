import asyncio
import hmac
import json
import logging
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, generate_latest
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from orchestrator import __version__, metrics
from orchestrator.auth import (
    Accounts,
    AuthError,
    EmailTakenError,
    RateLimitedError,
    RedisRateLimiter,
)
from orchestrator.config import get_settings
from orchestrator.dispatch import CeleryDispatcher, Dispatcher, QueueFullError
from orchestrator.events import SlowConsumerError
from orchestrator.health import http_check, postgres_check, redis_check, run_checks
from orchestrator.llm.base import AllProvidersFailedError
from orchestrator.logs import setup_logging
from orchestrator.runtime import build_runtime
from orchestrator.service import InvalidTransitionError, TaskService
from orchestrator.store.models import User
from orchestrator.store.repository import (
    StaleVersionError,
    TaskNotFoundError,
    TooManyActiveTasksError,
)
from orchestrator.usage import MICROS, BudgetExceededError, UsageStore, next_month

log = logging.getLogger(__name__)

COOKIE = "orchestrator_session"
SWEEP_EVERY_S = 30
RECHECK_STREAM_S = 60  # an open event stream stops this soon after signing out


async def sweep(app: FastAPI) -> None:
    """Put lost tasks back on the queue. Every API process runs this; see recover_stuck."""
    while True:
        await asyncio.sleep(SWEEP_EVERY_S)
        try:
            empty = await app.state.dispatcher.depth() == 0
            for task_id in await app.state.service.recover_stuck(include_queued=empty):
                log.warning("recovered task %s", task_id)
                await app.state.dispatcher.enqueue(task_id)
        except Exception:
            log.exception("sweep failed; trying again in %d s", SWEEP_EVERY_S)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_json)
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
        app.state.usage = rt.usage
        app.state.accounts = Accounts(rt.engine, RedisRateLimiter(rt.redis), settings.session_days)
        app.state.dispatcher = CeleryDispatcher(rt.redis, settings.max_queue_depth)
        sweeper = asyncio.create_task(sweep(app))
        yield
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper


class MetricsMiddleware:
    """Times requests by route. Plain ASGI, so event streams pass through untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in ("/events", "/metrics"):
            await self.app(scope, receive, send)
            return
        start, status_code = time.perf_counter(), 500

        async def capture(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            route = getattr(scope.get("route"), "path", "(none)")
            metrics.HTTP_SECONDS.labels(scope["method"], route, status_code).observe(
                time.perf_counter() - start
            )


class SignInIn(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(max_length=200)


class SignUpIn(SignInIn):
    password: str = Field(min_length=10, max_length=200)
    code: str = Field(default="", max_length=200)


class ModelUsageOut(BaseModel):
    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class MeOut(BaseModel):
    email: str
    spent_usd: float
    budget_usd: float
    resets_at: datetime
    max_active_tasks: int
    models: list[ModelUsageOut]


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
    cost_usd: float
    created_at: datetime
    updated_at: datetime


def create_app() -> FastAPI:
    app = FastAPI(
        title="Agent Orchestrator",
        version=__version__,
        lifespan=lifespan,
        redirect_slashes=False,  # behind a proxy the redirect would point to the wrong address
    )
    app.add_middleware(MetricsMiddleware)
    streams: Counter[uuid.UUID] = Counter()

    def service() -> TaskService:
        svc: TaskService = app.state.service
        return svc

    def dispatcher() -> Dispatcher:
        d: Dispatcher = app.state.dispatcher
        return d

    def accounts() -> Accounts:
        a: Accounts = app.state.accounts
        return a

    def usage() -> UsageStore:
        u: UsageStore = app.state.usage
        return u

    async def signed_in(request: Request) -> User:
        user = await accounts().user_for(request.cookies.get(COOKIE, ""))
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in first")
        return user

    CurrentUser = Annotated[User, Depends(signed_in)]  # noqa: N806

    def set_cookie(response: Response, token: str) -> None:
        s = get_settings()
        response.set_cookie(
            COOKIE,
            token,
            max_age=s.session_days * 86400,
            httponly=True,
            secure=s.cookie_secure,
            samesite="strict",
        )

    async def me_out(user: User) -> MeOut:
        spend = await usage().spend(user.id)
        return MeOut(
            email=user.email,
            spent_usd=spend.user_micros / MICROS,
            budget_usd=spend.user_budget_micros / MICROS,
            resets_at=next_month(datetime.now(UTC)),
            max_active_tasks=get_settings().user_max_active_tasks,
            models=[
                ModelUsageOut(
                    model=m.model,
                    calls=m.calls,
                    input_tokens=m.input_tokens,
                    output_tokens=m.output_tokens,
                    cost_usd=m.cost_micros / MICROS,
                )
                for m in await usage().by_model(user.id)
            ],
        )

    async def conflict(user: User, task_id: uuid.UUID, message: str) -> JSONResponse:
        """409 with the current task, so an optimistic client can roll back to the truth."""
        current = await service().repo.get(task_id, user.id)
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

    @app.exception_handler(RedisError)
    async def redis_down(_: Request, __: RedisError) -> JSONResponse:
        return JSONResponse(
            status_code=503, content={"detail": "queue unavailable"}, headers={"Retry-After": "2"}
        )

    @app.exception_handler(BudgetExceededError)
    async def over_budget(_: Request, exc: BudgetExceededError) -> JSONResponse:
        return JSONResponse(status_code=402, content={"detail": str(exc)})

    @app.exception_handler(TooManyActiveTasksError)
    async def too_many_active(_: Request, exc: TooManyActiveTasksError) -> JSONResponse:
        return JSONResponse(
            status_code=429, content={"detail": str(exc)}, headers={"Retry-After": "10"}
        )

    @app.exception_handler(RateLimitedError)
    async def rate_limited(_: Request, exc: RateLimitedError) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content={"detail": str(exc)},
            headers={"Retry-After": str(exc.retry_after_s)},
        )

    # -- accounts ----------------------------------------------------------------------

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    @app.post(
        "/auth/signup", tags=["accounts"], response_model=MeOut, status_code=status.HTTP_201_CREATED
    )
    async def sign_up(body: SignUpIn, request: Request, response: Response) -> Any:
        s = get_settings()
        if not s.signup_enabled:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign-up is closed.")
        code = s.signup_code.get_secret_value() if s.signup_code else ""
        if code and not hmac.compare_digest(body.code.encode(), code.encode()):
            await accounts().count_sign_up(client_ip(request))
            raise HTTPException(status.HTTP_403_FORBIDDEN, "That sign-up code is not valid.")
        try:
            user = await accounts().sign_up(body.email, body.password, client_ip(request))
        except EmailTakenError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "That email already has an account."
            ) from exc
        set_cookie(response, await accounts().start_session(user.id))
        return await me_out(user)

    @app.post("/auth/signin", tags=["accounts"], status_code=status.HTTP_204_NO_CONTENT)
    async def sign_in(body: SignInIn, request: Request, response: Response) -> None:
        try:
            token = await accounts().sign_in(body.email, body.password, client_ip(request))
        except AuthError as exc:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
        set_cookie(response, token)

    @app.post("/auth/signout", tags=["accounts"], status_code=status.HTTP_204_NO_CONTENT)
    async def sign_out(request: Request, response: Response) -> None:
        await accounts().sign_out(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE)

    @app.get("/me", tags=["accounts"], response_model=MeOut)
    async def me(user: CurrentUser) -> Any:
        """Who is signed in, and what they have spent this month."""
        return await me_out(user)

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

    @app.get("/metrics", include_in_schema=False)
    async def prometheus() -> Response:
        """For Prometheus on the internal network. nginx does not expose it."""
        reg = metrics.registry()
        body = generate_latest(reg)
        # Read when asked, not stored: these are the same whichever process answers.
        live = CollectorRegistry()
        for name, text, value in (
            ("orchestrator_queue_depth", "Tasks waiting", await dispatcher().depth()),
            ("orchestrator_queue_max", "MAX_QUEUE_DEPTH", get_settings().max_queue_depth),
            (
                "orchestrator_month_spend_usd",
                "Spent this month, all users",
                await usage().total_micros() / MICROS,
            ),
            (
                "orchestrator_month_budget_usd",
                "TOTAL_MONTHLY_BUDGET_USD",
                get_settings().total_monthly_budget_usd,
            ),
        ):
            Gauge(name, text, registry=live).set(value)
        return Response(body + generate_latest(live), media_type=CONTENT_TYPE_LATEST)

    # -- tasks -------------------------------------------------------------------------

    @app.post(
        "/tasks",
        tags=["tasks"],
        response_model=TaskOut,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            402: {"description": "Monthly budget used up"},
            429: {"description": "Queue full, or too many of your tasks are running"},
        },
    )
    async def submit(body: TaskIn, user: CurrentUser) -> Any:
        """Queue a task for the workers and return at once (202)."""
        await usage().check(user.id)
        try:
            await dispatcher().check_capacity()
        except QueueFullError as exc:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "queue is full", headers={"Retry-After": "5"}
            ) from exc
        task = await service().submit(user.id, body.task)
        await dispatcher().enqueue(task.id)
        return task

    @app.post("/tasks/run", tags=["tasks"], response_model=TaskOut)
    async def run_now(body: TaskIn, user: CurrentUser) -> Any:
        """Run a task inside this request, skipping the queue. Needs ENABLE_INLINE_RUN."""
        if not get_settings().enable_inline_run:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        await usage().check(user.id)
        svc = service()
        task = await svc.submit(user.id, body.task)
        try:
            return await svc.execute(task.id)
        except AllProvidersFailedError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, exc.errors) from exc

    @app.get("/tasks/{task_id}", tags=["tasks"], response_model=TaskOut)
    async def get_task(task_id: uuid.UUID, user: CurrentUser) -> Any:
        return await service().repo.get(task_id, user.id)

    @app.get("/tasks", tags=["tasks"], response_model=list[TaskOut])
    async def list_tasks(
        user: CurrentUser, limit: int = Query(50, ge=1, le=200), before: datetime | None = None
    ) -> Any:
        """Newest first. Pass the last item's `created_at` as `before` for the next page."""
        return await service().repo.list(user.id, limit=limit, before=before)

    @app.post(
        "/tasks/{task_id}/review",
        tags=["tasks"],
        response_model=TaskOut,
        responses={409: {"description": "Stale version or wrong status; body has the task"}},
    )
    async def review(task_id: uuid.UUID, body: ReviewIn, user: CurrentUser) -> Any:
        """Approve, revise (with feedback) or reject a task that is awaiting a human."""
        if body.action != "reject":
            await usage().check(user.id)
        try:
            task = await service().review(
                user.id, task_id, body.version, body.action, body.feedback
            )
        except StaleVersionError:
            return await conflict(user, task_id, "task changed since you loaded it")
        except InvalidTransitionError as exc:
            return await conflict(user, task_id, str(exc))
        await dispatcher().enqueue(task.id)
        return task

    @app.post("/tasks/{task_id}/cancel", tags=["tasks"], response_model=TaskOut)
    async def cancel(task_id: uuid.UUID, body: VersionIn, user: CurrentUser) -> Any:
        try:
            return await service().cancel(user.id, task_id, body.version)
        except StaleVersionError:
            return await conflict(user, task_id, "task changed since you loaded it")
        except InvalidTransitionError as exc:
            return await conflict(user, task_id, str(exc))

    @app.get("/queue", tags=["ops"])
    async def queue(_: CurrentUser) -> dict[str, int]:
        return {"depth": await dispatcher().depth(), "max": get_settings().max_queue_depth}

    @app.get("/events", tags=["tasks"])
    async def events(request: Request, user: CurrentUser) -> StreamingResponse:
        """Server-sent events for every change to your tasks. Works across API replicas."""
        if streams[user.id] >= get_settings().user_max_streams:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many open connections")

        async def stream() -> AsyncIterator[str]:
            streams[user.id] += 1
            events = service().events.subscribe(str(user.id))
            next_event = asyncio.ensure_future(anext(events))
            checked = time.monotonic()
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    if time.monotonic() - checked > RECHECK_STREAM_S:
                        if await accounts().user_for(request.cookies.get(COOKIE, "")) is None:
                            return  # signed out, or the account was disabled
                        checked = time.monotonic()
                    done, _ = await asyncio.wait({next_event}, timeout=15)
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    try:
                        event = next_event.result()
                    except SlowConsumerError:
                        return  # fell too far behind; the browser reconnects and refetches
                    data = {k: v for k, v in event.items() if k != "user_id"}
                    yield f"event: task\ndata: {json.dumps(data, default=str)}\n\n"
                    next_event = asyncio.ensure_future(anext(events))
            finally:
                streams[user.id] -= 1
                if not streams[user.id]:
                    del streams[user.id]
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
