"""API load test: how many requests the API takes, and how it behaves when the queue fills.

    uv run --with locust locust -f loadtest/locustfile.py --headless \
        -H http://localhost:8080 -u 200 -r 50 -t 60s --csv results/api

A 202 (queued) and a 429 (queue full, retry later) both count as correct answers:
under overload the API must refuse quickly, never time out or 5xx.
"""

import random
import uuid

from locust import FastHttpUser, between, events, task

TASKS = [
    "Write Python code to merge two sorted lists",
    "Research the trade-offs of Redis Streams vs Kafka",
    "Compare Postgres and MySQL for a small SaaS and write a short summary",
    "Write a haiku about distributed systems",
]


ACCOUNTS = 10  # signing in is slow on purpose (password hashing), so users share accounts
cookies: list[str] = []


@events.test_start.add_listener
def create_accounts(environment, **_) -> None:
    import requests

    for _i in range(ACCOUNTS):
        body = {"email": f"load-{uuid.uuid4().hex}@example.com", "password": "load test 123"}
        resp = requests.post(f"{environment.host}/auth/signup", json=body, timeout=30)
        resp.raise_for_status()
        cookies.append(resp.cookies["orchestrator_session"])


class ApiUser(FastHttpUser):
    wait_time = between(0.0, 0.2)

    def on_start(self) -> None:
        self.ids: list[str] = []
        self.headers = {"Cookie": f"orchestrator_session={random.choice(cookies)}"}

    @task(1)
    def submit(self) -> None:
        with self.client.post(
            "/tasks",
            json={"task": random.choice(TASKS)},
            headers=self.headers,
            name="POST /tasks",
            catch_response=True,
        ) as resp:
            if resp.status_code == 202:
                self.ids.append(resp.json()["id"])
                self.ids = self.ids[-20:]
                resp.success()
            elif resp.status_code == 429:
                resp.success()  # backpressure working as designed
            else:
                resp.failure(f"unexpected {resp.status_code}")

    @task(3)
    def poll(self) -> None:
        if self.ids:
            url = f"/tasks/{random.choice(self.ids)}"
            self.client.get(url, headers=self.headers, name="GET /tasks/{id}")

    @task(1)
    def list_recent(self) -> None:
        self.client.get("/tasks?limit=20", headers=self.headers, name="GET /tasks")
