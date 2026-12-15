import asyncio

import pytest
from pydantic import BaseModel

from orchestrator.llm.base import AllProvidersFailedError, T
from orchestrator.llm.fallback import CircuitBreaker, FallbackLLM


class Answer(BaseModel):
    text: str


class Stub:
    def __init__(self, name: str, *, fail: bool = False, hang: bool = False) -> None:
        self.name, self.fail, self.hang, self.calls = name, fail, hang, 0

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        self.calls += 1
        if self.hang:
            await asyncio.sleep(10)
        if self.fail:
            raise ConnectionError(f"{self.name} down")
        return schema.model_validate({"text": self.name})


async def test_uses_first_healthy_provider() -> None:
    a, b = Stub("a"), Stub("b")
    llm = FallbackLLM([a, b])
    assert (await llm.structured("s", "u", Answer)).text == "a"
    assert b.calls == 0


async def test_falls_back_on_error() -> None:
    llm = FallbackLLM([Stub("a", fail=True), Stub("b")])
    assert (await llm.structured("s", "u", Answer)).text == "b"
    assert llm.served == {"b": 1}


async def test_falls_back_on_timeout() -> None:
    llm = FallbackLLM([Stub("slow", hang=True), Stub("b")], timeout_s=0.05)
    assert (await llm.structured("s", "u", Answer)).text == "b"


async def test_all_failed_reports_every_error() -> None:
    llm = FallbackLLM([Stub("a", fail=True), Stub("b", fail=True)])
    with pytest.raises(AllProvidersFailedError) as err:
        await llm.structured("s", "u", Answer)
    assert set(err.value.errors) == {"a", "b"}


async def test_circuit_opens_and_skips_broken_provider() -> None:
    now = [0.0]
    broken, good = Stub("broken", fail=True), Stub("good")
    llm = FallbackLLM(
        [broken, good],
        breaker_factory=lambda: CircuitBreaker(threshold=2, cooldown_s=30, clock=lambda: now[0]),
    )
    for _ in range(5):
        await llm.structured("s", "u", Answer)
    assert broken.calls == 2  # opened after 2 failures, then skipped

    now[0] = 31.0  # cooldown passed: one probe is allowed through
    await llm.structured("s", "u", Answer)
    assert broken.calls == 3


def test_requires_a_provider() -> None:
    with pytest.raises(ValueError):
        FallbackLLM([])
