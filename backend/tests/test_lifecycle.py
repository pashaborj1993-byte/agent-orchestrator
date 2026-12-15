"""Queue, human review, cancel and optimistic-concurrency behaviour of the API."""

import uuid
from typing import Any

from conftest import make_graph
from fastapi.testclient import TestClient

from orchestrator.llm.base import T
from orchestrator.llm.mock import MockLLM

UNSURE = "Research something uncertain about quantum gravity"


def submit(client: TestClient, text: str) -> dict[str, Any]:
    resp = client.post("/tasks", json={"task": text})
    assert resp.status_code == 202, resp.text
    return resp.json()


def get(client: TestClient, task_id: str) -> dict[str, Any]:
    return client.get(f"/tasks/{task_id}").json()


def events(client: TestClient) -> list[str]:
    return [e["type"] for e in client.app.state.service.events.history]  # type: ignore[attr-defined]


def test_submit_returns_202_then_worker_completes(client: TestClient) -> None:
    queued = submit(client, "Write Python code to reverse a list")
    assert queued["status"] == "queued"
    done = get(client, queued["id"])
    assert done["status"] == "completed"
    assert done["answer"] and done["attempts"] == 1
    assert events(client)[:2] == ["created", "started"]
    assert events(client)[-1] == "completed"
    assert "progress" in events(client)


def test_full_queue_returns_429_with_retry_after(client: TestClient) -> None:
    client.app.state.dispatcher.full = True  # type: ignore[attr-defined]
    resp = client.post("/tasks", json={"task": "anything at all"})
    assert resp.status_code == 429
    assert resp.headers["retry-after"] == "5"
    assert client.get("/tasks").json() == []  # nothing was stored


def test_low_confidence_escalates_to_human(client: TestClient) -> None:
    task = get(client, submit(client, UNSURE)["id"])
    assert task["status"] == "awaiting_human"
    assert task["answer"] is None
    esc = task["escalation"]
    assert esc["reason"] == "low_confidence"
    assert all(i["confidence"] < esc["threshold"] for i in esc["items"])
    assert "escalated" in events(client)


def test_approve_resumes_and_completes(client: TestClient) -> None:
    task = get(client, submit(client, UNSURE)["id"])
    resp = client.post(
        f"/tasks/{task['id']}/review", json={"action": "approve", "version": task["version"]}
    )
    assert resp.status_code == 200
    final = get(client, task["id"])
    assert final["status"] == "completed"
    assert final["answer"]
    assert final["escalation"]["decision"]["action"] == "approve"
    assert final["attempts"] == 2  # ran once, paused, resumed once


def test_revise_passes_human_feedback_to_supervisor(client: TestClient) -> None:
    prompts: list[str] = []

    class Spy(MockLLM):
        async def structured(self, system: str, user: str, schema: type[T]) -> T:
            prompts.append(user)
            return await super().structured(system, user, schema)

    client.app.state.service.graph = make_graph(Spy())  # type: ignore[attr-defined]
    task = get(client, submit(client, UNSURE)["id"])
    client.post(
        f"/tasks/{task['id']}/review",
        json={"action": "revise", "feedback": "Use the 2024 data", "version": task["version"]},
    )
    assert get(client, task["id"])["status"] == "completed"
    assert "Use the 2024 data" in prompts[-1]


def test_reject_cancels(client: TestClient) -> None:
    task = get(client, submit(client, UNSURE)["id"])
    client.post(
        f"/tasks/{task['id']}/review", json={"action": "reject", "version": task["version"]}
    )
    final = get(client, task["id"])
    assert final["status"] == "cancelled"
    assert final["answer"] is None


def test_stale_review_gets_409_with_current_task(client: TestClient) -> None:
    task = get(client, submit(client, UNSURE)["id"])
    resp = client.post(
        f"/tasks/{task['id']}/review", json={"action": "approve", "version": task["version"] - 1}
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["task"]["version"] == task["version"]  # client can roll back to this
    assert get(client, task["id"])["status"] == "awaiting_human"  # nothing changed


def test_two_reviewers_race_only_one_wins(client: TestClient) -> None:
    task = get(client, submit(client, UNSURE)["id"])
    client.app.state.dispatcher.paused = True  # type: ignore[attr-defined]
    url, version = f"/tasks/{task['id']}/review", task["version"]
    first = client.post(url, json={"action": "approve", "version": version})
    second = client.post(url, json={"action": "reject", "version": version})
    assert (first.status_code, second.status_code) == (200, 409)
    assert second.json()["task"]["status"] == "queued"  # the loser sees the winner's change


def test_review_of_task_not_awaiting_human_is_409(client: TestClient) -> None:
    task = get(client, submit(client, "Write a haiku")["id"])
    assert task["status"] == "completed"
    resp = client.post(
        f"/tasks/{task['id']}/review", json={"action": "approve", "version": task["version"]}
    )
    assert resp.status_code == 409
    assert "completed" in resp.json()["detail"]


def test_cancel_queued_task_and_worker_skips_it(client: TestClient) -> None:
    client.app.state.dispatcher.paused = True  # type: ignore[attr-defined]
    task = submit(client, "Write a haiku")
    resp = client.post(f"/tasks/{task['id']}/cancel", json={"version": task["version"]})
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"

    svc = client.app.state.service  # type: ignore[attr-defined]
    after = client.portal.call(svc.execute, uuid.UUID(task["id"]))  # type: ignore[union-attr]
    assert after.status == "cancelled" and after.attempts == 0


def test_redelivered_message_runs_task_once(client: TestClient) -> None:
    task = submit(client, "Write a haiku")
    svc = client.app.state.service  # type: ignore[attr-defined]
    client.portal.call(svc.execute, uuid.UUID(task["id"]))  # type: ignore[union-attr]
    assert get(client, task["id"])["attempts"] == 1
