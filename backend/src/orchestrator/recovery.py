"""Finds tasks that fell through the cracks and puts them back on the queue.

Two things can strand a task: its worker dies half-way (the row says `running` but nobody is
running it), or its message never reaches the queue (the row says `queued` but nobody will
ever pick it up). Postgres is the source of truth, so both show up in one query each.

Every API replica runs this loop. That is safe: taking a task back is a compare-and-set, and
an extra message for a queued task is ignored by `TaskService.execute`.
"""

import asyncio
import logging

from orchestrator import metrics
from orchestrator.dispatch import Dispatcher
from orchestrator.service import TaskService

log = logging.getLogger(__name__)

# Longer than the longest retry delay (40 s), so a task waiting to retry is left alone.
DISPATCH_GRACE_S = 60.0


async def sweep(service: TaskService, dispatcher: Dispatcher) -> int:
    """One pass. Returns how many tasks were put back on the queue."""
    stranded = [
        task
        for run in await service.repo.expired_runs()
        if (task := await service.recover(run)) is not None
    ]
    try:
        queue_empty = await dispatcher.depth() == 0
    except Exception:
        log.warning("sweep: the queue is unreachable, trying again on the next pass")
        return 0
    undelivered = await service.repo.undelivered(DISPATCH_GRACE_S, queue_empty=queue_empty)
    metrics.TASKS_RECOVERED.labels("queued").inc(len(undelivered))
    stranded += undelivered
    sent = 0
    for task in stranded:
        sent += await service.dispatch(task.id, dispatcher)
    if sent:
        log.warning("sweep: put %d stranded task(s) back on the queue", sent)
    return sent


async def sweep_forever(service: TaskService, dispatcher: Dispatcher, interval_s: float) -> None:
    while True:
        await asyncio.sleep(interval_s)
        try:
            await sweep(service, dispatcher)
        except Exception:
            log.exception("sweep failed, trying again in %.0fs", interval_s)
