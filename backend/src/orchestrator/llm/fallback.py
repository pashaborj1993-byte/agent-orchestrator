"""Try providers in order; skip ones that keep failing (a simple circuit breaker)."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from orchestrator import metrics
from orchestrator.llm.base import LLM, AllProvidersFailedError, T

log = logging.getLogger(__name__)


@dataclass
class CircuitBreaker:
    """Opens after `threshold` consecutive failures; lets one call through after `cooldown_s`."""

    threshold: int = 3
    cooldown_s: float = 30.0
    clock: Callable[[], float] = time.monotonic
    failures: int = 0
    opened_at: float | None = None

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        return self.clock() - self.opened_at >= self.cooldown_s  # half-open probe

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = self.clock()


@dataclass
class FallbackLLM:
    providers: Sequence[LLM]
    timeout_s: float = 60.0
    breaker_factory: Callable[[], CircuitBreaker] = CircuitBreaker
    name: str = "fallback"
    served: Counter[str] = field(default_factory=Counter)

    def __post_init__(self) -> None:
        if not self.providers:
            raise ValueError("FallbackLLM needs at least one provider")
        self._breakers = {p.name: self.breaker_factory() for p in self.providers}

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        errors: dict[str, str] = {}
        for provider in self.providers:
            breaker = self._breakers[provider.name]
            if not breaker.allow():
                errors[provider.name] = "circuit open"
                metrics.LLM_CALLS.labels(provider.name, "skipped").inc()
                continue
            start = time.monotonic()
            try:
                result = await asyncio.wait_for(
                    provider.structured(system, user, schema), timeout=self.timeout_s
                )
            except Exception as exc:  # noqa: BLE001 - any provider error triggers fallback
                breaker.record_failure()
                metrics.LLM_CALLS.labels(provider.name, "error").inc()
                errors[provider.name] = f"{type(exc).__name__}: {exc}"[:200]
                log.warning("provider %s failed, falling back: %s", provider.name, exc)
                continue
            breaker.record_success()
            metrics.LLM_CALLS.labels(provider.name, "ok").inc()
            metrics.LLM_SECONDS.labels(provider.name).observe(time.monotonic() - start)
            self.served[provider.name] += 1
            return result
        raise AllProvidersFailedError(errors)
