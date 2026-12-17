"""Saved progress of the workflow in PostgreSQL."""

from contextlib import AbstractContextManager

from langgraph.checkpoint.postgres import PostgresSaver

from App.modules.agents.infrastructure import settings


def open_checkpoints() -> AbstractContextManager[PostgresSaver]:
    return PostgresSaver.from_conn_string(settings.database_url())


def prepare(url: str) -> None:
    """Create or update the tables of the checkpointer, which keeps its own list of migrations."""
    with PostgresSaver.from_conn_string(url) as checkpoints:
        checkpoints.setup()
