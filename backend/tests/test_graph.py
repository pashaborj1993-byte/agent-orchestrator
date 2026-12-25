import asyncio
import uuid

import pytest
from conftest import make_deps, make_graph
from fastapi.testclient import TestClient

from orchestrator.agents.graph import build_graph
from orchestrator.agents.schemas import Plan, Subtask
from orchestrator.llm.base import T
from orchestrator.llm.fallback import FallbackLLM
from orchestrator.llm.mock import MockLLM
from orchestrator.runctx import Run


@pytest.mark.usefixtures("in_task")
async def test_routes_to_matching_workers_and_uses_tools() -> None:
    graph = build_graph(make_deps())
    state = await graph.ainvoke({"task": "Research vector databases and write Python code"})
    workers = [s["worker"] for s in state["plan"]["subtasks"]]
    assert workers == ["coder", "researcher", "writer"]
    by_worker = {r["worker"]: r for r in state["results"]}
    # The coder really executed Python in a subprocess.
    assert by_worker["coder"]["tool_calls"][0]["tool"] == "run_python"
    assert by_worker["coder"]["tool_calls"][0]["output"].strip() == "42"
    assert by_worker["researcher"]["tool_calls"][0]["tool"] == "web_search"
    assert state["answer"]


@pytest.mark.usefixtures("in_task")
async def test_workers_run_in_parallel() -> None:
    # Each LLM call takes 0.2s. Path: recall, plan, (tool step + final step) x workers, synth.
    # Sequential workers would add >= 0.8s; parallel keeps it near 0.2 * 4.
    graph = build_graph(make_deps(MockLLM(latency_s=0.2)))
    loop = asyncio.get_running_loop()
    start = loop.time()
    await graph.ainvoke({"task": "Research X and code Y"})
    assert loop.time() - start < 1.3


class ToolSpammer(MockLLM):
    """Always asks for another tool call, to prove the step budget is enforced."""

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        from orchestrator.agents.schemas import WorkerStep

        if schema is WorkerStep:
            step = WorkerStep(
                thought="again",
                action="use_tool",
                tool="calculator",
                tool_input="1+1",
                content="",
                confidence=0.5,
            )
            return schema.model_validate(step.model_dump())
        return await super().structured(system, user, schema)


@pytest.mark.usefixtures("in_task")
async def test_tool_budget_is_enforced() -> None:
    deps = make_deps(ToolSpammer())
    deps.max_tool_steps = 3
    state = await build_graph(deps).ainvoke({"task": "code something"})
    assert all(len(r["tool_calls"]) == 3 for r in state["results"])


async def test_recall_feeds_past_work_into_plan(in_task: Run) -> None:
    seen: list[str] = []

    class Spy(MockLLM):
        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            if schema is Plan:
                seen.append(user)
            return await super().structured(system, user, schema)

    deps = make_deps(Spy())
    assert deps.memory is not None
    past = "Task: compare postgres and redis queues\nAnswer: use "
    await deps.memory.add(in_task.user_id, "1", past + "redis")
    await deps.memory.add(uuid.uuid4(), "2", past + "somebody else's secret")
    await build_graph(deps).ainvoke({"task": "compare redis and postgres for queues"})
    assert "use redis" in seen[0]
    assert "secret" not in seen[0]


class OutOfOrder(MockLLM):
    """Finishes workers in reverse order to prove results are re-ordered by plan index."""

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        if schema is Plan:
            plan = Plan(
                rationale="r",
                subtasks=[Subtask(worker="writer", instruction=f"step {i}") for i in range(3)],
            )
            return schema.model_validate(plan.model_dump())
        if "step 0" in user:
            await asyncio.sleep(0.05)
        return await super().structured(system, user, schema)


def _rebuild(client: TestClient, llm: object) -> None:
    svc = client.app.state.service  # type: ignore[attr-defined]
    svc.graph = make_graph(llm)  # type: ignore[arg-type]


def test_api_runs_task_persists_and_orders_results(client: TestClient) -> None:
    _rebuild(client, OutOfOrder())
    resp = client.post("/tasks/run", json={"task": "anything"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert [r["instruction"] for r in body["results"]] == ["step 0", "step 1", "step 2"]

    fetched = client.get(f"/tasks/{body['id']}").json()
    assert fetched["answer"] == body["answer"]
    assert [t["id"] for t in client.get("/tasks").json()] == [body["id"]]


def test_api_validates_input(client: TestClient) -> None:
    assert client.post("/tasks/run", json={"task": ""}).status_code == 422


def test_api_404(client: TestClient) -> None:
    assert client.get("/tasks/00000000-0000-0000-0000-000000000000").status_code == 404


def test_api_returns_503_and_marks_failed_when_all_providers_fail(client: TestClient) -> None:
    class Down(MockLLM):
        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            raise ConnectionError("down")

    _rebuild(client, FallbackLLM([Down()]))
    resp = client.post("/tasks/run", json={"task": "anything"})
    assert resp.status_code == 503
    assert "mock" in resp.json()["detail"]
    [task] = client.get("/tasks").json()
    assert task["status"] == "failed"
    assert "AllProvidersFailedError" in task["error"]
