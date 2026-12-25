"""Which user and task the current code is working for.

Set once when a worker starts a task. Agents, tools and model calls run inside it, so none of
them can forget whose memory to search or whose budget to charge.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Run:
    user_id: uuid.UUID
    task_id: uuid.UUID


_run: ContextVar[Run | None] = ContextVar("run", default=None)


@contextmanager
def running(run: Run) -> Iterator[None]:
    token = _run.set(run)
    try:
        yield
    finally:
        _run.reset(token)


def maybe_run() -> Run | None:
    return _run.get()


def current_run() -> Run:
    """Raises outside a task: better no answer than another user's data or a free call."""
    run = _run.get()
    if run is None:
        raise RuntimeError("not running inside a task")
    return run
