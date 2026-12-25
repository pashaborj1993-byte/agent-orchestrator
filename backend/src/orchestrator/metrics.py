"""Prometheus metrics.

The API and the workers both run several processes. With PROMETHEUS_MULTIPROC_DIR set (the
Docker setup does it), prometheus_client keeps the numbers in files there and `registry()`
adds them up; without it, you see the current process only.

Labels never hold user ids, emails or task text.
"""

import os

from prometheus_client import REGISTRY, CollectorRegistry, Counter, Histogram
from prometheus_client.multiprocess import MultiProcessCollector

HTTP_SECONDS = Histogram(
    "orchestrator_http_request_seconds", "API request time", ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)  # fmt: skip
TASKS = Counter("orchestrator_task_runs_total", "Finished task runs", ["status"])
TASK_SECONDS = Histogram(
    "orchestrator_task_run_seconds", "Time a worker spent on one run of a task",
    buckets=(1, 2.5, 5, 10, 20, 30, 60, 120, 300),
)  # fmt: skip
TASKS_RECOVERED = Counter(
    "orchestrator_tasks_recovered_total", "Tasks the sweeper found stuck", ["was"]
)
LLM_CALLS = Counter("orchestrator_llm_calls_total", "Model calls", ["provider", "outcome"])
LLM_SECONDS = Histogram(
    "orchestrator_llm_call_seconds", "Time of successful model calls", ["provider"],
    buckets=(0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60),
)  # fmt: skip
LLM_TOKENS = Counter("orchestrator_llm_tokens_total", "Tokens used", ["model", "kind"])
LLM_COST = Counter("orchestrator_llm_cost_usd_total", "Model cost in USD", ["model"])
TOOL_CALLS = Counter("orchestrator_tool_calls_total", "Tool calls", ["tool", "outcome"])


def registry() -> CollectorRegistry:
    if "PROMETHEUS_MULTIPROC_DIR" not in os.environ:
        return REGISTRY
    reg = CollectorRegistry()
    MultiProcessCollector(reg)  # type: ignore[no-untyped-call]
    return reg
