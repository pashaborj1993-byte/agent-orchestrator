from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLM(Protocol):
    """The only interface agents depend on: ask for a typed, validated answer."""

    name: str

    async def structured(self, system: str, user: str, schema: type[T]) -> T: ...


@dataclass(frozen=True)
class TokenUsage:
    model: str
    input_tokens: int
    output_tokens: int


_sink: ContextVar[list[TokenUsage] | None] = ContextVar("usage_sink", default=None)


@contextmanager
def collect_usage() -> Iterator[list[TokenUsage]]:
    """Collects what providers report inside the block, including calls that then failed."""
    used: list[TokenUsage] = []
    token = _sink.set(used)
    try:
        yield used
    finally:
        _sink.reset(token)


def report_usage(usage: TokenUsage) -> None:
    sink = _sink.get()
    if sink is not None:
        sink.append(usage)


class AllProvidersFailedError(RuntimeError):
    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__(f"all LLM providers failed: {errors}")
