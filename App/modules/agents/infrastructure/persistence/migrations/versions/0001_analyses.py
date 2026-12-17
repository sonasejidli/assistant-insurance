"""Create the analyses table and the audit trail of the decisions."""

from alembic import op


revision = "0001"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE claim_analyses (
            id TEXT PRIMARY KEY,
            submitted_by TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('running', 'awaiting_review', 'finalizing', 'completed', 'rejected', 'failed')),
            state JSONB NOT NULL,
            error TEXT,
            created_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL
        )
    """)
    op.execute("CREATE INDEX claim_analyses_status ON claim_analyses (status, created_at)")
    op.execute("CREATE INDEX claim_analyses_submitted_by ON claim_analyses (submitted_by, created_at)")
    # The primary key allows one decision per analysis.
    op.execute("""
        CREATE TABLE claim_reviews (
            analysis_id TEXT PRIMARY KEY REFERENCES claim_analyses (id),
            action TEXT NOT NULL CHECK (action IN ('approve', 'reject', 'edit')),
            reviewer TEXT NOT NULL,
            decided_at TIMESTAMPTZ NOT NULL,
            comment TEXT NOT NULL,
            outcome TEXT CHECK (outcome IN ('approve', 'deny', 'request_information')),
            amount NUMERIC(15, 2),
            currency TEXT
        )
    """)


def downgrade():
    op.execute("DROP TABLE claim_reviews")
    op.execute("DROP TABLE claim_analyses")
