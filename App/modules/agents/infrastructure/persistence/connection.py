"""Connections to PostgreSQL with a time limit on connecting and on every statement."""

from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from App.modules.agents.infrastructure import settings


CONNECT_TIMEOUT_SECONDS = 5


def connect(url: str, **options: Any) -> psycopg.Connection[Any]:
    """Open a connection. The caller closes it. Options in the address, such as the schema, are kept."""
    parameters: dict[str, Any] = dict(conninfo_to_dict(url))
    limit = f"-c statement_timeout={settings.statement_timeout_ms()}"
    parameters["options"] = f"{parameters.get('options', '')} {limit}".strip()
    parameters.setdefault("connect_timeout", CONNECT_TIMEOUT_SECONDS)
    return psycopg.connect(**parameters, **options)


def connect_for_checkpoints(url: str) -> psycopg.Connection[Any]:
    """A connection of the kind the LangGraph checkpointer expects."""
    return connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row)
