"""Add the outbox, the receipts of handled events and the state of the background work."""

from alembic import op


revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""
        ALTER TABLE claim_analyses
            ADD COLUMN job_status TEXT NOT NULL DEFAULT 'pending'
                CHECK (job_status IN ('pending', 'running', 'succeeded', 'failed')),
            ADD COLUMN job_attempts INTEGER NOT NULL DEFAULT 0
    """)
    op.execute("""
        UPDATE claim_analyses SET job_status = CASE
            WHEN status IN ('running', 'finalizing') THEN 'pending' WHEN status = 'failed' THEN 'failed' ELSE 'succeeded' END
    """)
    # An event is written in the transaction of the change it describes. The relay publishes it afterwards.
    op.execute("""
        CREATE TABLE outbox_events (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            version INTEGER NOT NULL,
            aggregate_id TEXT NOT NULL,
            correlation_id TEXT NOT NULL,
            payload JSONB NOT NULL,
            occurred_at TIMESTAMPTZ NOT NULL,
            published_at TIMESTAMPTZ,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_error TEXT
        )
    """)
    op.execute("CREATE INDEX outbox_events_waiting ON outbox_events (next_attempt_at) WHERE published_at IS NULL")
    op.execute("CREATE INDEX outbox_events_aggregate ON outbox_events (aggregate_id, occurred_at)")
    # The primary key lets each consumer handle an event once.
    op.execute("""
        CREATE TABLE processed_events (
            consumer TEXT NOT NULL,
            event_id TEXT NOT NULL,
            processed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (consumer, event_id)
        )
    """)
    # Work that the earlier version left unfinished continues through the same events as new work.
    op.execute("""
        INSERT INTO outbox_events (id, type, version, aggregate_id, correlation_id, payload, occurred_at)
        SELECT replace(gen_random_uuid()::text, '-', ''), 'claim.submitted', 1, id, id, '{}', now()
        FROM claim_analyses WHERE status = 'running'
    """)
    op.execute("""
        INSERT INTO outbox_events (id, type, version, aggregate_id, correlation_id, payload, occurred_at)
        SELECT replace(gen_random_uuid()::text, '-', ''), 'review.recorded', 1, a.id, a.id, jsonb_build_object('action', r.action), now()
        FROM claim_analyses a JOIN claim_reviews r ON r.analysis_id = a.id WHERE a.status = 'finalizing'
    """)


def downgrade():
    op.execute("DROP TABLE processed_events")
    op.execute("DROP TABLE outbox_events")
    op.execute("ALTER TABLE claim_analyses DROP COLUMN job_status, DROP COLUMN job_attempts")
