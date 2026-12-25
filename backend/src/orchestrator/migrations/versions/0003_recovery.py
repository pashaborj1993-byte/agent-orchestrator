"""Leases for running tasks, and when each task was sent to the queue."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "tasks", sa.Column("recoveries", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("tasks", sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "dispatched_at")
    op.drop_column("tasks", "recoveries")
    op.drop_column("tasks", "lease_until")
