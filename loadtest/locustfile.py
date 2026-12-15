"""API load test: how many requests the API takes, and how it behaves when the queue fills.

    uv run --with locust locust -f loadtest/locustfile.py --headless \
        -H http://localhost:8080 -u 200 -r 50 -t 60s --csv results/api

A 202 (queued) and a 429 (queue full, retry later) both count as correct answers:
under overload the API must refuse quickly, never time out or 5xx.
"""

import random

from locust import FastHttpUser, between, task

TASKS = [
    "Write Python code to merge two sorted lists",
    "Research the trade-offs of Redis Streams vs Kafka",
    "Compare Postgres and MySQL for a small SaaS and write a short summary",
    "Write a haiku about distributed systems",
]


class ApiUser(FastHttpUser):
    wait_time = between(0.0, 0.2)

    def on_start(self) -> None:
        self.ids: list[str] = []

    @task(1)
    def submit(self) -> None:
        with self.client.post(
            "/tasks", json={"task": random.choice(TASKS)}, name="POST /tasks", catch_response=True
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
            self.client.get(f"/tasks/{random.choice(self.ids)}", name="GET /tasks/{id}")

    @task(1)
    def list_recent(self) -> None:
        self.client.get("/tasks?limit=20", name="GET /tasks")
