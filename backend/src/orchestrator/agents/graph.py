"""The supervisor graph.

recall (memory) -> plan -> workers in parallel, each with a tool loop
    -> review (pauses for a human if any worker is unsure) -> synthesize
"""

import logging
import operator
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send, interrupt

from orchestrator.agents import prompts
from orchestrator.agents.schemas import FinalAnswer, Plan, Subtask, WorkerStep
from orchestrator.llm.base import LLM
from orchestrator.memory.store import MemoryStore
from orchestrator.runctx import current_run
from orchestrator.tools.base import ToolRegistry

log = logging.getLogger(__name__)


class ToolTrace(TypedDict):
    tool: str
    input: str
    output: str


class WorkerResult(TypedDict):
    index: int
    worker: str
    instruction: str
    content: str
    confidence: float
    tool_calls: list[ToolTrace]


class HumanDecision(TypedDict, total=False):
    action: Literal["approve", "revise", "reject"]
    feedback: str


class State(TypedDict, total=False):
    task: str
    memories: list[str]
    plan: dict[str, Any]  # Plan.model_dump(): plain JSON keeps checkpoints portable
    results: Annotated[list[WorkerResult], operator.add]
    human: HumanDecision
    answer: str


class WorkerInput(TypedDict):
    task: str
    index: int
    subtask: dict[str, Any]  # Subtask.model_dump(), for the same reason as State.plan


@dataclass
class AgentDeps:
    llm: LLM
    tools: ToolRegistry
    memory: MemoryStore | None = None
    max_tool_steps: int = 4
    recall_k: int = 3
    recall_min_score: float = 0.35
    # Below this, a worker's result is shown to a human before the answer is written.
    escalation_threshold: float = 0.6


def build_graph(deps: AgentDeps, **compile_kwargs: Any) -> CompiledStateGraph[Any, Any, Any, Any]:
    llm = deps.llm

    async def recall(state: State) -> State:
        if deps.memory is None:
            return {"memories": []}
        try:
            hits = await deps.memory.search(current_run().user_id, state["task"], k=deps.recall_k)
        except Exception:  # memory is an optimisation; never fail a task over it
            log.exception("memory recall failed")
            return {"memories": []}
        return {"memories": [h.text for h in hits if h.score >= deps.recall_min_score]}

    async def plan(state: State) -> State:
        user = f"Task: {state['task']}"
        if state.get("memories"):
            past = "\n---\n".join(state["memories"])
            user = f"{prompts.RECALL_HEADER}\n{past}\n\n{user}"
        plan = await llm.structured(prompts.SUPERVISOR, user, Plan)
        return {"plan": plan.model_dump()}

    def fan_out(state: State) -> list[Send]:
        return [
            Send("worker", WorkerInput(task=state["task"], index=i, subtask=s.model_dump()))
            for i, s in enumerate(Plan.model_validate(state["plan"]).subtasks)
        ]

    async def worker(inp: WorkerInput) -> State:
        sub = Subtask.model_validate(inp["subtask"])
        tools = deps.tools.subset(prompts.WORKER_TOOLS[sub.worker])
        system = prompts.WORKERS[sub.worker] + prompts.WORKER_SUFFIX.format(
            max_steps=deps.max_tool_steps,
            tool_names=", ".join(t.name for t in tools) or "(none)",
            tool_docs="\n".join(f"- {t.name}: {t.description}" for t in tools),
        )
        transcript = f"Overall task: {inp['task']}\n\nYour part:\n{sub.instruction}"
        traces: list[ToolTrace] = []
        allowed = {t.name for t in tools}

        step = await llm.structured(system, transcript, WorkerStep)
        while step.action == "use_tool" and len(traces) < deps.max_tool_steps:
            tool = deps.tools.get(step.tool) if step.tool in allowed else None
            output = (
                await tool.run(step.tool_input) if tool else f"ERROR: unknown tool {step.tool!r}"
            )
            traces.append(ToolTrace(tool=step.tool, input=step.tool_input, output=output))
            transcript += f"\n\nCalled {step.tool}({step.tool_input!r})\nObservation:\n{output}"
            if len(traces) == deps.max_tool_steps:
                transcript += "\n\nTool budget used up. Give your final result now."
            step = await llm.structured(system, transcript, WorkerStep)

        result = WorkerResult(
            index=inp["index"],
            worker=sub.worker,
            instruction=sub.instruction,
            content=step.content or step.thought,
            confidence=step.confidence,
            tool_calls=traces,
        )
        return {"results": [result]}

    def review(state: State) -> State:
        """Human-in-the-loop. `interrupt` checkpoints the graph and stops; the run resumes
        here with the human's decision (possibly hours later, on another worker)."""
        unsure = [r for r in state["results"] if r["confidence"] < deps.escalation_threshold]
        if not unsure:
            return {}
        decision: HumanDecision = interrupt(
            {
                "reason": "low_confidence",
                "threshold": deps.escalation_threshold,
                "items": [
                    {k: r[k] for k in ("index", "worker", "instruction", "content", "confidence")}
                    for r in sorted(unsure, key=lambda r: r["index"])
                ],
            }
        )
        return {"human": decision}

    def after_review(state: State) -> str:
        return END if state.get("human", {}).get("action") == "reject" else "synthesize"

    async def synthesize(state: State) -> State:
        ordered = sorted(state["results"], key=lambda r: r["index"])
        material = "\n\n".join(f"## {r['worker']}\n{r['content']}" for r in ordered)
        user = f"Task: {state['task']}\n\nResults:\n{material}"
        feedback = state.get("human", {}).get("feedback")
        if feedback:
            user += f"\n\n{prompts.HUMAN_FEEDBACK_HEADER}\n{feedback}"
        out = await llm.structured(prompts.SYNTHESIZER, user, FinalAnswer)
        return {"answer": out.answer}

    g = StateGraph(State)
    g.add_node("recall", recall)
    g.add_node("plan", plan)
    g.add_node("worker", worker)  # type: ignore[arg-type]
    g.add_node("review", review)
    g.add_node("synthesize", synthesize)
    g.add_edge(START, "recall")
    g.add_edge("recall", "plan")
    g.add_conditional_edges("plan", fan_out, ["worker"])
    g.add_edge("worker", "review")
    g.add_conditional_edges("review", after_review, ["synthesize", END])
    g.add_edge("synthesize", END)
    return g.compile(**compile_kwargs)
