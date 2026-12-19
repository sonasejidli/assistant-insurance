"""Keep the trace of the work that wrote an event, so that the relay and the workers continue it."""

from alembic import op


revision = "0003"
down_revision = "0002"


def upgrade():
    # Empty for events written before, and by processes of the earlier version that still run during an update.
    op.execute("ALTER TABLE outbox_events ADD COLUMN trace_context TEXT")


def downgrade():
    op.execute("ALTER TABLE outbox_events DROP COLUMN trace_context")
