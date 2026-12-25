"""A deterministic, offline LLM. Used for tests, demos without API keys and load tests."""

import asyncio
import re

from orchestrator.agents.schemas import FinalAnswer, Plan, Subtask, WorkerName, WorkerStep
from orchestrator.llm.base import T, TokenUsage, report_usage

_ROUTES: list[tuple[WorkerName, re.Pattern[str]]] = [
    ("coder", re.compile(r"\b(code|script|function|implement|sql|python|bug)\b", re.I)),
    ("researcher", re.compile(r"\b(research|find|compare|look up|market|sources?)\b", re.I)),
]


class MockLLM:
    def __init__(self, name: str = "mock", latency_s: float = 0.0) -> None:
        self.name = name
        self.latency_s = latency_s

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        if self.latency_s:
            await asyncio.sleep(self.latency_s)
        report_usage(TokenUsage("mock", (len(system) + len(user)) // 4, 200))
        if schema is Plan:
            return schema.model_validate(self._plan(user).model_dump())
        if schema is WorkerStep:
            return schema.model_validate(self._step(system, user).model_dump())
        if schema is FinalAnswer:
            return schema.model_validate({"answer": self._answer(user)})
        raise NotImplementedError(f"MockLLM has no canned answer for {schema.__name__}")

    @staticmethod
    def _step(system: str, transcript: str) -> WorkerStep:
        """Call the first available tool once, then finish."""
        tools_line = next((ln for ln in system.splitlines() if ln.startswith("TOOLS:")), "")
        tools = [t.strip() for t in tools_line.removeprefix("TOOLS:").split(",") if t.strip()]
        tools = [t for t in tools if t != "(none)"]
        part = transcript.split("Your part:\n", 1)[-1].split("\n\n", 1)[0]
        if tools and "Observation:" not in transcript:
            tool = tools[0]
            arg = {"run_python": "print(6 * 7)", "calculator": "6 * 7"}.get(tool, part[:100])
            return WorkerStep(
                thought=f"Use {tool}.",
                action="use_tool",
                tool=tool,
                tool_input=arg,
                content="",
                confidence=0.5,
            )
        task_line = next(
            (ln for ln in transcript.splitlines() if ln.startswith("Overall task:")), ""
        )
        unsure = "uncertain" in task_line.lower()  # lets demos and tests trigger escalation
        return WorkerStep(
            thought="Done.",
            action="finish",
            tool="",
            tool_input="",
            content=f"Mock result for: {part[:200]}",
            confidence=0.3 if unsure else 0.9,
        )

    @staticmethod
    def _answer(prompt: str) -> str:
        task = prompt.split("\n", 1)[0].removeprefix("Task: ")
        workers = re.findall(r"^## (\w+)$", prompt, re.M)
        text = (
            f"(Mock model) Answer to: {task}\n\n"
            f"Combined the work of {len(workers)} agents: {', '.join(workers)}."
        )
        if "human reviewer" in prompt:
            note = prompt.rsplit("disagree:\n", 1)[-1].strip()
            text += f"\n\nApplied the reviewer's note: {note}"
        return text

    @staticmethod
    def _plan(task_prompt: str) -> Plan:
        task = task_prompt.rsplit("Task:", 1)[-1].strip()  # past tasks may precede it
        subtasks = [
            Subtask(worker=worker, instruction=f"{worker}: {task}")
            for worker, pattern in _ROUTES
            if pattern.search(task)
        ]
        subtasks.append(Subtask(worker="writer", instruction=f"Write up the result for: {task}"))
        return Plan(rationale="Keyword routing (mock model).", subtasks=subtasks)
