"""Celery worker. Start with:  celery -A orchestrator.worker worker -Q agents -c 4

Each worker process keeps one asyncio event loop and one runtime (DB pools, graph),
created after fork, and reuses them for every task.
"""

import asyncio
import logging
import uuid
from contextlib import AsyncExitStack
from typing import Any

from celery import Celery, Task
from celery.signals import (
    setup_logging as celery_setup_logging,
)
from celery.signals import (
    worker_init,
    worker_process_init,
    worker_process_shutdown,
)
from prometheus_client import start_http_server

from orchestrator import metrics
from orchestrator.config import get_settings
from orchestrator.llm.base import AllProvidersFailedError
from orchestrator.logs import setup_logging
from orchestrator.runtime import Runtime, build_runtime
from orchestrator.usage import BudgetExceededError

log = logging.getLogger(__name__)
settings = get_settings()

celery_app = Celery("orchestrator", broker=settings.redis_url)
celery_app.conf.update(
    task_default_queue="agents",
    # Redelivery alone can't finish a crashed task (its row still says `running`): the lease
    # and the sweeper in recovery.py do that. This only avoids losing messages not yet started.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # long tasks: don't hoard messages on one worker
    # TaskService stops a run at task_timeout_s and records why. This is the backstop for a
    # process so stuck that it can't; Celery kills it and the sweeper picks up the task.
    task_time_limit=settings.task_timeout_s + 30,
    broker_transport_options={"visibility_timeout": settings.task_timeout_s + 120},
    task_ignore_result=True,  # state lives in Postgres, not the result backend
)

_loop: asyncio.AbstractEventLoop | None = None
_runtime: Runtime | None = None
_stack: AsyncExitStack | None = None


@celery_setup_logging.connect
def _logging(**_: Any) -> None:
    setup_logging(settings.log_json)


@worker_init.connect
def _metrics(**_: Any) -> None:
    start_http_server(settings.worker_metrics_port, registry=metrics.registry())


@worker_process_init.connect
def _init(**_: Any) -> None:
    global _loop, _runtime, _stack
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    _stack = AsyncExitStack()
    # A prefork process runs one task at a time: 1 (+1 overflow) + 1 connections is enough.
    _runtime = _loop.run_until_complete(
        build_runtime(settings, _stack, pool_size=1, checkpoint_pool_size=1)
    )


@worker_process_shutdown.connect
def _shutdown(**_: Any) -> None:
    if _loop and _stack:
        _loop.run_until_complete(_stack.aclose())


@celery_app.task(bind=True, name="orchestrator.run_task", max_retries=3)
def run_task(self: Task, task_id: str) -> None:
    assert _loop is not None and _runtime is not None, "worker runtime not initialised"
    service = _runtime.service
    tid = uuid.UUID(task_id)
    try:
        _loop.run_until_complete(service.execute(tid))
    except AllProvidersFailedError as exc:
        # Every model provider is down: transient. Back off and retry (10s, 20s, 40s).
        if self.request.retries < self.max_retries:
            _loop.run_until_complete(service.requeue_for_retry(tid))
            raise self.retry(exc=exc, countdown=10 * 2**self.request.retries) from exc
        log.error("task %s failed after %d retries", task_id, self.request.retries)
    except BudgetExceededError as exc:
        log.warning("task %s stopped: %s", task_id, exc)  # stored on the task
