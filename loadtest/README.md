# Load tests

All numbers in the main README come from these scripts. The machine was **one 4-vCPU VM
(Xeon 2.1 GHz, 16 GB RAM)** running everything at once: Postgres, Redis and ChromaDB in
Docker, the API (2 uvicorn processes), Celery workers **and the load generator itself**. So
these numbers are a floor: on separate machines every part has more room.

Models are the offline mock with **0.5 s per LLM call** (`LLM_PROVIDERS=mock`,
`MOCK_LATENCY_S=0.5`), so the tests measure the orchestration, not an API provider's speed
or your bill.

| Script | Question it answers | Raw output |
|---|---|---|
| `locustfile.py` | How many requests can the API take, and how fast? | `results/intake-*_stats.csv` |
| `locustfile.py` with a small `MAX_QUEUE_DEPTH` | Under overload, does it refuse cleanly? | `results/overload-200u_stats.csv` |
| `drain.py` | How many tasks per second do N workers finish? | `results/drain.txt` |
| `sse_fanout.py` | How many people can watch live, and how fast do they see changes? | `results/sse.txt` |

## Reproduce

```bash
# The limits per user are raised, because the load comes from a few accounts.
export LLM_PROVIDERS=mock MOCK_LATENCY_S=0.5 USER_MAX_ACTIVE_TASKS=100000 USER_MAX_STREAMS=100000
MAX_QUEUE_DEPTH=100000 docker compose up --build -d

# API: 100 users for 25 s. Creates 10 accounts, the most one address may create in an hour;
# to run it again sooner: docker compose exec redis redis-cli flushall
uv run --with locust --with requests locust -f loadtest/locustfile.py --headless \
    -H http://localhost:8080 -u 100 -r 50 -t 25s --csv loadtest/results/intake-100u

# Workers: 200 tasks with 16 worker processes
WORKER_CONCURRENCY=16 docker compose up -d worker
uv run --with httpx python loadtest/drain.py -n 200

# Live viewers
uv run --with httpx python loadtest/sse_fanout.py -n 1000
```
