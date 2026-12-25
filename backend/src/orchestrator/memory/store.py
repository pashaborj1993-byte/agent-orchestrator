"""Semantic memory: past tasks and answers, searchable by meaning.

Memories belong to a user, and `search` only ever returns that user's own.
"""

import math
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from orchestrator.memory.embeddings import Embedder


@dataclass(frozen=True)
class Memory:
    id: str
    text: str
    score: float


class MemoryStore(Protocol):
    async def add(self, user_id: uuid.UUID, id: str, text: str) -> None: ...
    async def search(self, user_id: uuid.UUID, query: str, k: int = 3) -> list[Memory]: ...


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class InMemoryStore:
    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self._items: dict[str, tuple[uuid.UUID, str, list[float]]] = {}

    async def add(self, user_id: uuid.UUID, id: str, text: str) -> None:
        [vec] = await self._embedder.embed([text])
        self._items[id] = (user_id, text, vec)

    async def search(self, user_id: uuid.UUID, query: str, k: int = 3) -> list[Memory]:
        if not self._items:
            return []
        [q] = await self._embedder.embed([query])
        scored = [
            Memory(id=i, text=t, score=_cosine(q, v))
            for i, (owner, t, v) in self._items.items()
            if owner == user_id
        ]
        return sorted(scored, key=lambda m: m.score, reverse=True)[:k]


class ChromaStore:
    """ChromaDB-backed store. We pass our own embeddings, so the server needs no model."""

    def __init__(self, client: Any, embedder: Embedder, collection: str = "task_memory") -> None:
        self._client, self._embedder, self._name = client, embedder, collection
        self._collection: Any = None

    async def _coll(self) -> Any:
        if self._collection is None:
            self._collection = await self._client.get_or_create_collection(
                self._name, metadata={"hnsw:space": "cosine"}, embedding_function=None
            )
        return self._collection

    async def add(self, user_id: uuid.UUID, id: str, text: str) -> None:
        [vec] = await self._embedder.embed([text])
        coll = await self._coll()
        await coll.upsert(
            ids=[id], documents=[text], embeddings=[vec], metadatas=[{"user_id": str(user_id)}]
        )

    async def search(self, user_id: uuid.UUID, query: str, k: int = 3) -> list[Memory]:
        [vec] = await self._embedder.embed([query])
        coll = await self._coll()
        res = await coll.query(query_embeddings=[vec], n_results=k, where={"user_id": str(user_id)})
        if not res["ids"] or not res["ids"][0]:
            return []
        return [
            Memory(id=i, text=d, score=1.0 - dist)
            for i, d, dist in zip(
                res["ids"][0], res["documents"][0], res["distances"][0], strict=True
            )
        ]
