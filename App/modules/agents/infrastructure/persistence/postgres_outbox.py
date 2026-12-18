"""The outbox in PostgreSQL: events wait here, in the database of the change they describe, until the broker has them."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
import logging
from typing import Any

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from App.modules.agents.application.ports import Pending
from App.modules.agents.domain.events import Envelope, Event, envelope
from App.modules.agents.infrastructure.persistence.connection import connect
from App.shared.application.errors import StorageFailure


log = logging.getLogger(__name__)


def write(db: psycopg.Cursor[Any], events: Sequence[Event]) -> None:
    """Add events inside the transaction of the caller."""
    for event in map(envelope, events):
        db.execute(
            """INSERT INTO outbox_events (id, type, version, aggregate_id, correlation_id, payload, occurred_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (event.event_id, event.type, event.version, event.aggregate_id, event.correlation_id, Jsonb(event.payload),
             event.occurred_at))


class PostgresBatch:
    def __init__(self, db: psycopg.Cursor[DictRow], rows: list[DictRow]):
        self.db = db
        self.events: Sequence[Pending] = [
            Pending(Envelope(row["id"], row["type"], row["version"], row["aggregate_id"], row["correlation_id"],
                             row["occurred_at"], row["payload"]), row["attempts"]) for row in rows]

    def published(self, event_id: str) -> None:
        self.db.execute("UPDATE outbox_events SET published_at = now(), last_error = NULL WHERE id = %s", (event_id,))

    def postponed(self, event_id: str, seconds: float, error: str) -> None:
        self.db.execute(
            """UPDATE outbox_events SET attempts = attempts + 1, last_error = %s,
                      next_attempt_at = now() + make_interval(secs => %s) WHERE id = %s""",
            (error, seconds, event_id))


class PostgresOutbox:
    def __init__(self, url: Callable[[], str]):
        self.url = url

    @contextmanager
    def _open(self) -> Iterator[psycopg.Cursor[DictRow]]:
        try:
            with connect(self.url()) as db:
                yield db.cursor(row_factory=dict_row)
        except psycopg.Error as exc:
            log.error("Outbox storage failure (%s)", type(exc).__name__)
            raise StorageFailure("outbox_storage_error") from None

    @contextmanager
    def batch(self, limit: int):
        """One transaction. The row locks keep other relays away, and SKIP LOCKED lets them take other events meanwhile."""
        with self._open() as db:
            rows = db.execute(
                """SELECT id, type, version, aggregate_id, correlation_id, payload, occurred_at, attempts FROM outbox_events
                   WHERE published_at IS NULL AND next_attempt_at <= now()
                   ORDER BY occurred_at, id LIMIT %s FOR UPDATE SKIP LOCKED""", (limit,)).fetchall()
            yield PostgresBatch(db, rows)

    def waiting(self) -> tuple[int, float]:
        with self._open() as db:
            row = db.execute(
                """SELECT count(*) AS waiting, COALESCE(EXTRACT(EPOCH FROM now() - min(occurred_at)), 0)::float AS lag
                   FROM outbox_events WHERE published_at IS NULL""").fetchone()
        return (row["waiting"], max(0.0, row["lag"])) if row else (0, 0.0)
