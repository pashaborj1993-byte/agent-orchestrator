"""Worker throughput: submit N tasks at once and time how long the workers take to finish.

    uv run --with httpx python loadtest/drain.py --url http://localhost:8080 -n 200

Run it with different worker counts (docker compose up --scale worker=N) to see scaling.
"""

import argparse
import asyncio
import statistics
import time
import uuid
from datetime import datetime

import httpx

DONE = {"completed", "failed", "cancelled", "awaiting_human"}


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8080")
    p.add_argument("-n", type=int, default=200)
    p.add_argument("--label", default="")
    args = p.parse_args()

    async with httpx.AsyncClient(base_url=args.url, timeout=30) as client:
        signup = {"email": f"load-{uuid.uuid4().hex}@example.com", "password": "load test 123"}
        (await client.post("/auth/signup", json=signup)).raise_for_status()
        t0 = time.perf_counter()
        sem = asyncio.Semaphore(50)

        async def submit(i: int) -> str:
            async with sem:
                r = await client.post("/tasks", json={"task": f"Write Python code for job {i}"})
                r.raise_for_status()
                return str(r.json()["id"])

        ids = await asyncio.gather(*(submit(i) for i in range(args.n)))
        submitted = time.perf_counter() - t0

        pending = set(ids)
        tasks: dict[str, dict] = {}
        while pending:
            await asyncio.sleep(0.5)
            batch = list(pending)[:100]
            for r in await asyncio.gather(*(client.get(f"/tasks/{i}") for i in batch)):
                t = r.json()
                if t["status"] in DONE:
                    pending.discard(t["id"])
                    tasks[t["id"]] = t
        total = time.perf_counter() - t0

    def ts(s: str) -> float:
        return datetime.fromisoformat(s).timestamp()

    latencies = sorted(ts(t["updated_at"]) - ts(t["created_at"]) for t in tasks.values())
    ok = sum(t["status"] == "completed" for t in tasks.values())

    def pct(q: float) -> float:
        return latencies[min(len(latencies) - 1, int(q * len(latencies)))]

    print(
        f"{args.label} n={args.n} completed={ok} submit_all={submitted:.2f}s "
        f"drain={total:.1f}s throughput={args.n / total:.1f} tasks/s "
        f"latency p50={statistics.median(latencies):.1f}s p95={pct(0.95):.1f}s max={latencies[-1]:.1f}s"
    )


if __name__ == "__main__":
    asyncio.run(main())
