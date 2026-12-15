"""Task events for live UIs. Redis pub/sub fans them out across API replicas."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Protocol

from redis.asyncio import Redis

CHANNEL = "task-events"


class EventBus(Protocol):
    async def publish(self, event: dict[str, Any]) -> None: ...
    def subscribe(self) -> AsyncIterator[dict[str, Any]]: ...


class RedisEventBus:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, event: dict[str, Any]) -> None:
        await self._redis.publish(CHANNEL, json.dumps(event, default=str))

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(CHANNEL)
        try:
            async for msg in pubsub.listen():
                if msg["type"] == "message":
                    yield json.loads(msg["data"])
        finally:
            await pubsub.unsubscribe(CHANNEL)
            await pubsub.aclose()


class InMemoryEventBus:
    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()

    async def publish(self, event: dict[str, Any]) -> None:
        self.history.append(event)
        for q in self._subs:
            q.put_nowait(event)

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subs.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)
