"""Task events for live UIs.

Each API process holds ONE Redis subscription and fans events out to its own browser
connections in memory. (A Redis subscription per browser would hit Redis' connection
limit at a few hundred viewers; this way 1,000 viewers cost one Redis connection.)

Every event names the task's owner, and only that user's connections receive it.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Protocol

from redis.asyncio import Redis

log = logging.getLogger(__name__)

CHANNEL = "task-events"
QUEUE_SIZE = 256  # per viewer; a viewer that falls this far behind gets disconnected


class EventBus(Protocol):
    async def publish(self, event: dict[str, Any]) -> None: ...
    def subscribe(self, user_id: str) -> AsyncIterator[dict[str, Any]]: ...


Subscriber = asyncio.Queue[dict[str, Any] | None]


class SlowConsumerError(Exception):
    pass


class _Fanout:
    """In-process broadcast to many subscribers with bounded per-subscriber queues."""

    def __init__(self) -> None:
        self._subs: dict[str, set[Subscriber]] = {}

    def deliver(self, event: dict[str, Any]) -> None:
        for q in list(self._subs.get(event["user_id"], ())):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # Never let one slow browser hold up the rest: drop it; EventSource reconnects.
                self._remove(event["user_id"], q)
                with contextlib.suppress(asyncio.QueueFull):
                    q.get_nowait()
                    q.put_nowait(None)

    def _remove(self, user_id: str, q: Subscriber) -> None:
        subs = self._subs.get(user_id, set())
        subs.discard(q)
        if not subs:
            self._subs.pop(user_id, None)

    async def stream(self, user_id: str) -> AsyncIterator[dict[str, Any]]:
        q: Subscriber = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subs.setdefault(user_id, set()).add(q)
        try:
            while (event := await q.get()) is not None:
                yield event
            raise SlowConsumerError
        finally:
            self._remove(user_id, q)


class RedisEventBus:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._fanout = _Fanout()
        self._listener: asyncio.Task[None] | None = None

    async def publish(self, event: dict[str, Any]) -> None:
        await self._redis.publish(CHANNEL, json.dumps(event, default=str))

    async def subscribe(self, user_id: str) -> AsyncIterator[dict[str, Any]]:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())
        async for event in self._fanout.stream(user_id):
            yield event

    async def _listen(self) -> None:
        backoff = 0.5
        while True:
            try:
                async with self._redis.pubsub() as pubsub:
                    await pubsub.subscribe(CHANNEL)
                    backoff = 0.5
                    async for msg in pubsub.listen():
                        if msg["type"] == "message":
                            self._fanout.deliver(json.loads(msg["data"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("event listener lost Redis; reconnecting in %.1fs", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10)

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener


class InMemoryEventBus:
    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self._fanout = _Fanout()

    async def publish(self, event: dict[str, Any]) -> None:
        self.history.append(event)
        self._fanout.deliver(event)

    async def subscribe(self, user_id: str) -> AsyncIterator[dict[str, Any]]:
        async for event in self._fanout.stream(user_id):
            yield event
