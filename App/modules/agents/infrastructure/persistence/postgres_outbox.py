"""The outbox in PostgreSQL: events wait here, in the database of the change they describe, until the broker has them."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import logging
from typing import Any

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from App.modules.agents.application.ports import Pending
from App.modules.agents.domain.events import ClaimSubmitted, Envelope, Event, ReviewRecorded, envelope
from App.shared.application.errors import StorageFailure
from App.shared.infrastructure import telemetry
from App.shared.infrastructure.postgres import Database


log = logging.getLogger(__name__)


def write(db: psycopg.Cursor[Any], events: Sequence[Event]) -> None:
    """Add events inside the transaction of the caller.

    The running trace is stored with them, so the relay and the worker continue it instead of starting new ones.
    """
    trace = telemetry.current_trace()
    for event in map(envelope, events):
        db.execute(
            """INSERT INTO outbox_events (id, type, version, aggregate_id, correlation_id, payload, occurred_at, trace_context)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (event.event_id, event.type, event.version, event.aggregate_id, event.correlation_id, Jsonb(event.payload),
             event.occurred_at, trace))


class PostgresBatch:
    def __init__(self, db: psycopg.Cursor[DictRow], rows: list[DictRow]):
        self.db = db
        self.events: Sequence[Pending] = [
            Pending(Envelope(row["id"], row["type"], row["version"], row["aggregate_id"], row["correlation_id"],
                             row["occurred_at"], row["payload"]), row["attempts"], row["trace_context"]) for row in rows]

    def published(self, event_id: str) -> None:
        self.db.execute("UPDATE outbox_events SET published_at = now(), last_error = NULL WHERE id = %s", (event_id,))

    def postponed(self, event_id: str, seconds: float, error: str) -> None:
        self.db.execute(
            """UPDATE outbox_events SET attempts = attempts + 1, last_error = %s,
                      next_attempt_at = now() + make_interval(secs => %s) WHERE id = %s""",
            (error, seconds, event_id))


class PostgresOutbox:
    """Always on the primary: the row locks that keep two relays apart exist only there."""

    def __init__(self, database: Database):
        self.database = database

    @contextmanager
    def _open(self) -> Iterator[psycopg.Cursor[DictRow]]:
        try:
            with self.database.transaction() as db:
                yield db.cursor(row_factory=dict_row)
        except psycopg.Error as exc:
            log.error("Outbox storage failure (%s)", type(exc).__name__)
            raise StorageFailure("outbox_storage_error") from None

    @contextmanager
    def batch(self, limit: int):
        """One transaction. The row locks keep other relays away, and SKIP LOCKED lets them take other events meanwhile."""
        with self._open() as db:
            rows = db.execute(
                """SELECT id, type, version, aggregate_id, correlation_id, payload, occurred_at, attempts, trace_context
                   FROM outbox_events
                   WHERE published_at IS NULL AND next_attempt_at <= now()
                   ORDER BY occurred_at, id LIMIT %s FOR UPDATE SKIP LOCKED""", (limit,)).fetchall()
            yield PostgresBatch(db, rows)

    def waiting(self) -> tuple[int, float]:
        with self._open() as db:
            row = db.execute(
                """SELECT count(*) AS waiting, COALESCE(EXTRACT(EPOCH FROM now() - min(occurred_at)), 0)::float AS lag
                   FROM outbox_events WHERE published_at IS NULL""").fetchone()
        return (row["waiting"], max(0.0, row["lag"])) if row else (0, 0.0)

    def publish_unfinished(self) -> int:
        with self._open() as db:
            # The event that a worker has to handle next: the claim for an analysis that runs, the decision for one
            # that is being finished. One that a worker has handled is left alone.
            return db.execute(
                """UPDATE outbox_events e SET published_at = NULL, attempts = 0, next_attempt_at = now(), last_error = NULL
                   FROM claim_analyses a
                   WHERE e.aggregate_id = a.id AND e.published_at IS NOT NULL
                     AND ((a.status = 'running' AND e.type = %s) OR (a.status = 'finalizing' AND e.type = %s))
                     AND NOT EXISTS (SELECT 1 FROM processed_events p WHERE p.event_id = e.id)""",
                (ClaimSubmitted.name, ReviewRecorded.name)).rowcount
