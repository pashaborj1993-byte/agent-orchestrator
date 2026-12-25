"""Builds the real dependency graph from settings. Tests build fakes instead."""

from urllib.parse import urlparse

import httpx

from orchestrator.config import Settings, has_secret
from orchestrator.memory.embeddings import Embedder, HashEmbedder, LangChainEmbedder
from orchestrator.memory.store import MemoryStore
from orchestrator.runctx import current_run
from orchestrator.tools.base import Tool, ToolRegistry
from orchestrator.tools.calculator import calculator
from orchestrator.tools.python_exec import run_python
from orchestrator.tools.sandbox import SandboxClient
from orchestrator.tools.web_search import WebSearch


def build_embedder(s: Settings) -> Embedder:
    choice = s.embeddings
    if choice == "auto":
        own_key = has_secret(s.openai_api_key) and not s.openai_compatible_url
        choice = "openai" if own_key else "hash"
    if choice == "openai":
        from langchain_openai import OpenAIEmbeddings

        return LangChainEmbedder(
            OpenAIEmbeddings(model="text-embedding-3-small", api_key=s.openai_api_key)
        )
    if choice == "ollama":
        from langchain_ollama import OllamaEmbeddings

        return LangChainEmbedder(
            OllamaEmbeddings(model=s.ollama_embed_model, base_url=s.ollama_url)
        )
    if choice == "hash":
        return HashEmbedder()
    raise ValueError(f"unknown embeddings: {choice!r}")


async def build_chroma(s: Settings, embedder: Embedder) -> MemoryStore:
    import chromadb

    from orchestrator.memory.store import ChromaStore

    url = urlparse(s.chroma_url)
    client = await chromadb.AsyncHttpClient(
        host=url.hostname or "localhost", port=url.port or 8000, ssl=url.scheme == "https"
    )
    return ChromaStore(client, embedder)


def build_tools(s: Settings, http: httpx.AsyncClient, memory: MemoryStore | None) -> ToolRegistry:
    tools = [
        Tool("calculator", "Evaluate arithmetic, e.g. 'sqrt(2) * 10 ** 3'.", calculator),
    ]
    if s.code_exec != "off":
        run = SandboxClient(s.sandbox_socket) if s.code_exec == "sandbox" else run_python
        tools.append(
            Tool(
                "run_python",
                "Run a short Python 3 script (standard library, no network) and return stdout.",
                run,
            )
        )
    if s.enable_web_search:
        tools.append(
            Tool("web_search", "Search the web (Wikipedia). Input: a query.", WebSearch(http))
        )
    if memory is not None:
        store = memory

        async def memory_search(query: str) -> str:
            hits = await store.search(current_run().user_id, query, k=3)
            return "\n---\n".join(f"(score {h.score:.2f}) {h.text}" for h in hits) or "Nothing."

        tools.append(
            Tool("memory_search", "Search this user's past tasks and answers.", memory_search)
        )
    return ToolRegistry(tools)
