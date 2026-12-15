"""The supervisor graph: plan -> workers in parallel (fan-out) -> synthesize (fan-in)."""

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from orchestrator.agents import prompts
from orchestrator.agents.schemas import FinalAnswer, Plan, Subtask, WorkerOutput
from orchestrator.llm.base import LLM


class WorkerResult(TypedDict):
    index: int
    worker: str
    instruction: str
    content: str
    confidence: float


class State(TypedDict, total=False):
    task: str
    plan: Plan
    results: Annotated[list[WorkerResult], operator.add]
    answer: str


class WorkerInput(TypedDict):
    task: str
    index: int
    subtask: Subtask


def build_graph(llm: LLM, **compile_kwargs: Any) -> CompiledStateGraph[Any, Any, Any, Any]:
    async def plan(state: State) -> State:
        result = await llm.structured(prompts.SUPERVISOR, f"Task: {state['task']}", Plan)
        return {"plan": result}

    def fan_out(state: State) -> list[Send]:
        return [
            Send("worker", WorkerInput(task=state["task"], index=i, subtask=s))
            for i, s in enumerate(state["plan"].subtasks)
        ]

    async def worker(inp: WorkerInput) -> State:
        sub = inp["subtask"]
        system = prompts.WORKERS[sub.worker] + prompts.WORKER_SUFFIX
        user = f"Overall task: {inp['task']}\n\nYour part:\n{sub.instruction}"
        out = await llm.structured(system, user, WorkerOutput)
        result = WorkerResult(
            index=inp["index"],
            worker=sub.worker,
            instruction=sub.instruction,
            content=out.content,
            confidence=out.confidence,
        )
        return {"results": [result]}

    async def synthesize(state: State) -> State:
        ordered = sorted(state["results"], key=lambda r: r["index"])
        material = "\n\n".join(f"## {r['worker']}\n{r['content']}" for r in ordered)
        out = await llm.structured(
            prompts.SYNTHESIZER, f"Task: {state['task']}\n\nResults:\n{material}", FinalAnswer
        )
        return {"answer": out.answer, "results": []}

    g = StateGraph(State)
    g.add_node("plan", plan)
    g.add_node("worker", worker)  # type: ignore[arg-type]
    g.add_node("synthesize", synthesize)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", fan_out, ["worker"])
    g.add_edge("worker", "synthesize")
    g.add_edge("synthesize", END)
    return g.compile(**compile_kwargs)
