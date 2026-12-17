"""Create the accounts and sessions tables."""

from alembic import op


revision = "0001"
down_revision = None


def upgrade():
    op.execute("""
        CREATE TABLE accounts (
            email TEXT PRIMARY KEY,
            salt BYTEA NOT NULL,
            password_hash BYTEA NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE sessions (
            token_hash BYTEA PRIMARY KEY,
            email TEXT NOT NULL REFERENCES accounts (email),
            expires_at BIGINT NOT NULL
        )
    """)


def downgrade():
    op.execute("DROP TABLE sessions")
    op.execute("DROP TABLE accounts")
