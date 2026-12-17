"""Mark the accounts that may decide on analyzed claims."""

from alembic import op


revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("ALTER TABLE accounts ADD COLUMN reviewer BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade():
    op.execute("ALTER TABLE accounts DROP COLUMN reviewer")
