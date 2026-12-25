import uuid

from orchestrator.memory.embeddings import HashEmbedder
from orchestrator.memory.store import InMemoryStore

ME = uuid.uuid4()


async def test_finds_most_similar_task_first() -> None:
    store = InMemoryStore(HashEmbedder())
    await store.add(ME, "a", "How do I deploy FastAPI with Docker Compose?")
    await store.add(ME, "b", "Best pasta recipe with tomatoes and basil")
    await store.add(ME, "c", "Kubernetes deployment for a Python web API")
    hits = await store.search(ME, "deploy a FastAPI app using Docker", k=2)
    assert hits[0].id == "a"
    assert hits[0].score > hits[1].score


async def test_empty_store_returns_nothing() -> None:
    assert await InMemoryStore(HashEmbedder()).search(ME, "anything") == []


async def test_upsert_replaces() -> None:
    store = InMemoryStore(HashEmbedder())
    await store.add(ME, "a", "old text")
    await store.add(ME, "a", "new text")
    [hit] = await store.search(ME, "new text")
    assert hit.text == "new text"


async def test_search_never_returns_another_users_memory() -> None:
    store = InMemoryStore(HashEmbedder())
    await store.add(uuid.uuid4(), "a", "the merger plan")
    assert await store.search(ME, "the merger plan") == []
