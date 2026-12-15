from orchestrator.memory.embeddings import HashEmbedder
from orchestrator.memory.store import InMemoryStore


async def test_finds_most_similar_task_first() -> None:
    store = InMemoryStore(HashEmbedder())
    await store.add("a", "How do I deploy FastAPI with Docker Compose?", {})
    await store.add("b", "Best pasta recipe with tomatoes and basil", {})
    await store.add("c", "Kubernetes deployment for a Python web API", {})
    hits = await store.search("deploy a FastAPI app using Docker", k=2)
    assert hits[0].id == "a"
    assert hits[0].score > hits[1].score


async def test_empty_store_returns_nothing() -> None:
    assert await InMemoryStore(HashEmbedder()).search("anything") == []


async def test_upsert_replaces() -> None:
    store = InMemoryStore(HashEmbedder())
    await store.add("a", "old text", {})
    await store.add("a", "new text", {"v": 2})
    [hit] = await store.search("new text")
    assert hit.text == "new text" and hit.metadata == {"v": 2}
