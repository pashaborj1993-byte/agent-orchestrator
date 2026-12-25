import enum
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON, Uuid


class TaskStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_HUMAN = "awaiting_human"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


def now(offset_s: float = 0) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=offset_s)


class Base(DeclarativeBase):
    pass


JsonType = JSON().with_variant(JSONB(), "postgresql")


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), unique=True)  # always lower case
    password_hash: Mapped[str] = mapped_column(String(200))
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Overrides USER_MONTHLY_BUDGET_USD for this user. Money is stored in millionths of a USD.
    budget_micros: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LoginSession(Base):
    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # never the token
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_sessions_user", "user_id"),
        Index("ix_sessions_expires", "expires_at"),
    )


class MonthlyUsage(Base):
    """Running totals per user, month and model. Small, so a budget check is cheap."""

    __tablename__ = "monthly_usage"

    month: Mapped[str] = mapped_column(String(7), primary_key=True)  # "2026-12", UTC
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(String(100), primary_key=True)
    calls: Mapped[int] = mapped_column(BigInteger, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_micros: Mapped[int] = mapped_column(BigInteger, default=0)


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Null only for tasks from before accounts existed; nobody can see those until an
    # operator assigns them (`python -m orchestrator.cli adopt-tasks`).
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None
    )
    task: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default=TaskStatus.QUEUED)
    plan: Mapped[dict[str, Any] | None] = mapped_column(JsonType, default=None)
    results: Mapped[list[dict[str, Any]]] = mapped_column(JsonType, default=list)
    answer: Mapped[str | None] = mapped_column(Text, default=None)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    # Set while a human must review: what is uncertain, and later their decision.
    escalation: Mapped[dict[str, Any] | None] = mapped_column(JsonType, default=None)
    # Goes up each time a worker claims the task, so it also tells one run from the next:
    # a run may only write while `attempts` is still the number it claimed (a fencing token).
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # While running: the worker must renew this, or the task counts as abandoned.
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Runs lost to a dead worker. A task that keeps killing workers is failed, not retried.
    recoveries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # While queued: when its message reached the queue. None means it may never have been sent.
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # Incremented on every write. Clients send it back to detect lost updates
    # (optimistic concurrency), which the UI's optimistic updates rely on.
    version: Mapped[int] = mapped_column(Integer, default=1)
    cost_micros: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    __table_args__ = (
        Index("ix_tasks_status_created", "status", "created_at"),
        Index("ix_tasks_user_created", "user_id", "created_at"),
    )

    @property
    def cost_usd(self) -> float:
        return self.cost_micros / 1_000_000
