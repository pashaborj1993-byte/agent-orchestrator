"""Live-update fan-out: open N event streams, create a task, time until every client sees it.

    uv run --with httpx python loadtest/sse_fanout.py --url http://localhost:8080 -n 1000
"""

import argparse
import asyncio
import json
import time
import uuid

import httpx


async def listen(client: httpx.AsyncClient, ready: asyncio.Queue[None]) -> tuple[str, float]:
    """Return the id of the first task-created event and when it arrived."""
    async with client.stream("GET", "/events") as resp:
        async for line in resp.aiter_lines():
            if line.startswith(": connected"):
                ready.put_nowait(None)
            elif line.startswith("data:"):
                ev = json.loads(line[5:])
                if ev["type"] == "created":
                    return ev["task_id"], time.perf_counter()
    raise RuntimeError("stream closed early")


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8080")
    p.add_argument("-n", type=int, default=1000)
    args = p.parse_args()

    limits = httpx.Limits(max_connections=args.n + 10)
    async with httpx.AsyncClient(base_url=args.url, timeout=None, limits=limits) as client:
        signup = {"email": f"load-{uuid.uuid4().hex}@example.com", "password": "load test 123"}
        (await client.post("/auth/signup", json=signup)).raise_for_status()
        ready: asyncio.Queue[None] = asyncio.Queue()
        listeners = [asyncio.create_task(listen(client, ready)) for _ in range(args.n)]

        t_conn = time.perf_counter()
        for _ in range(args.n):
            await asyncio.wait_for(ready.get(), timeout=60)
        print(f"{args.n} streams open in {time.perf_counter() - t_conn:.1f}s")

        t0 = time.perf_counter()
        resp = await client.post("/tasks", json={"task": "Write a haiku about fan-out"})
        task_id = resp.json()["id"]
        seen = await asyncio.wait_for(asyncio.gather(*listeners), timeout=60)
        assert all(i == task_id for i, _ in seen), "run this on an otherwise idle stack"
        delays = sorted((t - t0) * 1000 for _, t in seen)
        print(
            f"all {len(delays)} clients got the event: p50={delays[len(delays) // 2]:.0f} ms "
            f"p99={delays[int(len(delays) * 0.99) - 1]:.0f} ms max={delays[-1]:.0f} ms"
        )


if __name__ == "__main__":
    asyncio.run(main())
