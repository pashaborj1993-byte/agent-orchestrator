"""Alembic environment. `orchestrator.migrate` opens the connection and passes it in."""

from alembic import context

from orchestrator.store.models import Base

context.configure(
    connection=context.config.attributes["connection"],
    target_metadata=Base.metadata,
    compare_type=True,
)
with context.begin_transaction():
    context.run_migrations()
