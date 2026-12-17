"""Alembic runs this file. migrate.py supplies the connection."""

from alembic import context


context.configure(connection=context.config.attributes["connection"], version_table="agents_schema_version")
with context.begin_transaction():
    context.run_migrations()
