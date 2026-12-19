"""Connections of this module to PostgreSQL, with a time limit on connecting and on every statement."""

from collections.abc import Callable
from typing import Any

import psycopg
from psycopg.rows import dict_row

from App.modules.agents.infrastructure import settings
from App.shared.infrastructure.postgres import Database, none, parameters, zero


def open_database(url: Callable[[], str] = settings.database_url, *, pooled: bool = True) -> Database:
    """The database as the adapters use it.

    Pooled, it keeps connections open and reads lists from the replica, if one is configured and fresh enough.
    Unpooled, every transaction opens its own connection to the primary.
    """
    return Database(
        url, replica=settings.database_read_url if pooled else none, pool_size=settings.db_pool_size if pooled else zero,
        statement_timeout_ms=settings.statement_timeout_ms, max_lag_seconds=settings.read_max_lag_seconds, name="claims")


def connect(url: str, **options: Any) -> psycopg.Connection[Any]:
    """Open a connection outside the pool. The caller closes it. Options in the address, such as the schema, are kept."""
    return psycopg.connect(**parameters(url, settings.statement_timeout_ms()), **options)


def connect_for_checkpoints(url: str) -> psycopg.Connection[Any]:
    """A connection of the kind the LangGraph checkpointer expects."""
    return connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row)
