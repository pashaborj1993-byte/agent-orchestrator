import asyncio

import pytest

from orchestrator.events import QUEUE_SIZE, InMemoryEventBus, SlowConsumerError


async def test_every_subscriber_gets_every_event() -> None:
    bus = InMemoryEventBus()
    streams = [bus.subscribe("u1") for _ in range(50)]
    pending = [asyncio.ensure_future(anext(s)) for s in streams]
    await asyncio.sleep(0)
    await bus.publish({"user_id": "u1", "type": "created", "task_id": "1"})
    got = await asyncio.gather(*pending)
    assert all(e["task_id"] == "1" for e in got)


async def test_events_reach_only_their_owner() -> None:
    bus = InMemoryEventBus()
    mine, theirs = bus.subscribe("u1"), bus.subscribe("u2")
    first_mine, first_theirs = (
        asyncio.ensure_future(anext(mine)),
        asyncio.ensure_future(anext(theirs)),
    )
    await asyncio.sleep(0)
    await bus.publish({"user_id": "u1", "task_id": "1"})
    assert (await first_mine)["task_id"] == "1"
    await asyncio.sleep(0)
    assert not first_theirs.done()
    first_theirs.cancel()


async def test_slow_subscriber_is_dropped_without_blocking_others() -> None:
    bus = InMemoryEventBus()
    slow, fast = bus.subscribe("u1"), bus.subscribe("u1")
    first_slow = asyncio.ensure_future(anext(slow))
    first_fast = asyncio.ensure_future(anext(fast))
    await asyncio.sleep(0)
    await bus.publish({"user_id": "u1", "n": 0})
    await first_slow, await first_fast

    for n in range(1, QUEUE_SIZE + 5):  # slow never reads; fast keeps up
        await bus.publish({"user_id": "u1", "n": n})
        assert (await anext(fast))["n"] == n

    with pytest.raises(SlowConsumerError):
        while True:
            await anext(slow)
