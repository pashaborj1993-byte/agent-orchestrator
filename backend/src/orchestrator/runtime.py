"""Builds the shared runtime (DB, memory, graph, service) for the API and the workers."""

from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from orchestrator.agents.graph import AgentDeps, build_graph
from orchestrator.config import Settings
from orchestrator.deps import build_chroma, build_embedder, build_tools
from orchestrator.events import RedisEventBus
from orchestrator.llm.factory import build_llm
from orchestrator.migrate import psycopg_url, verify_schema
from orchestrator.service import TaskService
from orchestrator.store.repository import TaskRepository
from orchestrator.usage import MeteredLLM, UsageStore


@dataclass
class Runtime:
    engine: AsyncEngine
    redis: Redis
    service: TaskService
    usage: UsageStore


async def build_runtime(
    s: Settings, stack: AsyncExitStack, *, pool_size: int, checkpoint_pool_size: int
) -> Runtime:
    """Every process opens at most pool_size * 2 + checkpoint_pool_size Postgres connections.
    Keep (API processes + worker processes) * that number under Postgres max_connections."""
    engine = create_async_engine(
        s.database_url,
        pool_size=pool_size,
        max_overflow=pool_size,
        pool_timeout=5,
    )
    stack.push_async_callback(engine.dispose)
    redis = Redis.from_url(s.redis_url)
    stack.push_async_callback(redis.aclose)
    tool_http = await stack.enter_async_context(httpx.AsyncClient(timeout=15))

    await verify_schema(engine)
    repo = TaskRepository(engine)
    usage = UsageStore(
        engine, s.model_prices, s.user_monthly_budget_usd, s.total_monthly_budget_usd
    )

    # LangGraph checkpoints let a paused (human review) run resume on any worker.
    pool = AsyncConnectionPool(
        psycopg_url(s.database_url),
        min_size=1,
        max_size=checkpoint_pool_size,
        timeout=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open()
    stack.push_async_callback(pool.close)
    checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]

    memory = await build_chroma(s, build_embedder(s))
    deps = AgentDeps(
        llm=MeteredLLM(build_llm(s), usage),
        tools=build_tools(s, tool_http, memory),
        memory=memory,
        escalation_threshold=s.escalation_threshold,
    )
    graph = build_graph(deps, checkpointer=checkpointer)
    events = RedisEventBus(redis)
    stack.push_async_callback(events.close)
    service = TaskService(
        repo,
        graph,
        memory,
        events,
        lease_s=s.task_lease_s,
        run_timeout_s=s.task_timeout_s,
        max_recoveries=s.max_recoveries,
        max_active=s.user_max_active_tasks,
    )
    return Runtime(engine=engine, redis=redis, service=service, usage=usage)
