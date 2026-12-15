import hashlib
import math
import re
from typing import Protocol

_WORD = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder:
    """Offline bag-of-words embedding (feature hashing). No model download, deterministic.

    Good enough for tests, demos and load tests. Use OpenAI or Ollama embeddings for
    real semantic recall.
    """

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in _WORD.findall(text.lower()):
            h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big")
            vec[h % self.dim] += 1.0 if (h >> 63) == 0 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class LangChainEmbedder:
    def __init__(self, model: object) -> None:
        self._model = model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self._model.aembed_documents(texts)  # type: ignore[attr-defined,no-any-return]
