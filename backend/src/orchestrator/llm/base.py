from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLM(Protocol):
    """The only interface agents depend on: ask for a typed, validated answer."""

    name: str

    async def structured(self, system: str, user: str, schema: type[T]) -> T: ...


class AllProvidersFailedError(RuntimeError):
    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__(f"all LLM providers failed: {errors}")
