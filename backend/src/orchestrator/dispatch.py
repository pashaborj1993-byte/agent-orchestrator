"""How the API hands work to workers."""

import asyncio
import uuid
from typing import Protocol

from redis.asyncio import Redis


class QueueFullError(Exception):
    pass


class Dispatcher(Protocol):
    async def enqueue(self, task_id: uuid.UUID) -> None: ...
    async def depth(self) -> int: ...
    async def check_capacity(self) -> None: ...


class CeleryDispatcher:
    """Publishes to Celery. Refuses new work when the backlog is too deep, so a traffic
    spike gets fast 429s instead of an ever-growing queue and timeouts."""

    def __init__(self, redis: Redis, max_depth: int, queue: str = "agents") -> None:
        self._redis, self._max_depth, self._queue = redis, max_depth, queue

    async def depth(self) -> int:
        return int(await self._redis.llen(self._queue))

    async def check_capacity(self) -> None:
        if await self.depth() >= self._max_depth:
            raise QueueFullError

    async def enqueue(self, task_id: uuid.UUID) -> None:
        from orchestrator.worker import run_task

        # Celery's publish is blocking I/O; keep it off the event loop.
        await asyncio.to_thread(run_task.apply_async, args=[str(task_id)], queue=self._queue)
