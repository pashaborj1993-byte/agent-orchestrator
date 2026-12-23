from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from orchestrator import metrics

ToolFn = Callable[[str], Awaitable[str]]

MAX_OBSERVATION_CHARS = 4000


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    fn: ToolFn

    async def run(self, tool_input: str) -> str:
        """Run the tool. Errors become observations so the agent can recover."""
        try:
            out = await self.fn(tool_input)
            metrics.TOOL_CALLS.labels(self.name, "ok").inc()
        except Exception as exc:  # noqa: BLE001 - surface any tool failure to the agent
            metrics.TOOL_CALLS.labels(self.name, "error").inc()
            out = f"ERROR: {type(exc).__name__}: {exc}"
        if len(out) > MAX_OBSERVATION_CHARS:
            out = out[:MAX_OBSERVATION_CHARS] + "\n...[truncated]"
        return out


class ToolRegistry:
    def __init__(self, tools: list[Tool]) -> None:
        self._tools = {t.name: t for t in tools}

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def subset(self, names: list[str]) -> list[Tool]:
        return [self._tools[n] for n in names if n in self._tools]
