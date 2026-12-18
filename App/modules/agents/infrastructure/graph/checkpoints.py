"""Saved progress of the workflow in PostgreSQL."""

from collections.abc import Iterator
from contextlib import contextmanager

from langgraph.checkpoint.postgres import PostgresSaver

from App.modules.agents.infrastructure import settings
from App.modules.agents.infrastructure.persistence.connection import connect_for_checkpoints


@contextmanager
def open_checkpoints(url: str | None = None) -> Iterator[PostgresSaver]:
    with connect_for_checkpoints(url or settings.database_url()) as db:
        yield PostgresSaver(db)


def prepare(url: str) -> None:
    """Create or update the tables of the checkpointer, which keeps its own list of migrations."""
    with open_checkpoints(url) as checkpoints:
        checkpoints.setup()
