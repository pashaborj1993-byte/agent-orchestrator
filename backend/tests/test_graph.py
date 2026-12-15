import asyncio

from fastapi.testclient import TestClient

from orchestrator.agents.graph import build_graph
from orchestrator.agents.schemas import Plan, Subtask
from orchestrator.llm.base import T
from orchestrator.llm.mock import MockLLM


async def test_routes_to_matching_workers() -> None:
    graph = build_graph(MockLLM())
    state = await graph.ainvoke({"task": "Research vector databases and write Python code"})
    workers = [s.worker for s in state["plan"].subtasks]
    assert workers == ["coder", "researcher", "writer"]
    assert len(state["results"]) == 3
    assert state["answer"]


async def test_workers_run_in_parallel() -> None:
    # 3 workers x 0.2s each: sequential would take >= 0.6s for that stage alone.
    graph = build_graph(MockLLM(latency_s=0.2))
    loop = asyncio.get_running_loop()
    start = loop.time()
    await graph.ainvoke({"task": "Research X and code Y"})
    elapsed = loop.time() - start
    assert elapsed < 0.95  # plan (0.2) + workers in parallel (0.2) + synth (0.2) + slack


class OutOfOrder(MockLLM):
    """Finishes workers in reverse order to prove results are re-ordered by plan index."""

    async def structured(self, system: str, user: str, schema: type[T]) -> T:
        if schema is Plan:
            plan = Plan(
                rationale="r",
                subtasks=[Subtask(worker="researcher", instruction=f"step {i}") for i in range(3)],
            )
            return schema.model_validate(plan.model_dump())
        if "step 0" in user:
            await asyncio.sleep(0.05)
        return await super().structured(system, user, schema)


def test_api_runs_task_and_orders_results(client: TestClient) -> None:
    client.app.state.graph = build_graph(OutOfOrder())  # type: ignore[attr-defined]
    resp = client.post("/tasks/run", json={"task": "anything"})
    assert resp.status_code == 200
    body = resp.json()
    assert [r["instruction"] for r in body["results"]] == ["step 0", "step 1", "step 2"]


def test_api_validates_input(client: TestClient) -> None:
    assert client.post("/tasks/run", json={"task": ""}).status_code == 422


def test_api_returns_503_when_all_providers_fail(client: TestClient) -> None:
    from orchestrator.llm.fallback import FallbackLLM

    class Down(MockLLM):
        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            raise ConnectionError("down")

    client.app.state.graph = build_graph(FallbackLLM([Down()]))  # type: ignore[attr-defined]
    resp = client.post("/tasks/run", json={"task": "anything"})
    assert resp.status_code == 503
    assert "mock" in resp.json()["detail"]
