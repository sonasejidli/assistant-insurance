"""PostgreSQL storage of analyses and of the decisions made on them."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
import logging
from typing import Any, LiteralString

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from App.modules.agents.application.ports import Receipt
from App.modules.agents.application.serialization import dump, load
from App.modules.agents.domain.decision import Review
from App.modules.agents.domain.events import Event
from App.modules.agents.domain.state import Analysis, AnalysisState, Job, Status
from App.modules.agents.infrastructure.persistence import postgres_outbox
from App.shared.application.errors import StorageFailure
from App.shared.infrastructure.postgres import Database


log = logging.getLogger(__name__)
SELECT: LiteralString = """
    SELECT a.*, r.action, r.reviewer, r.decided_at, r.comment, r.outcome, r.amount, r.currency
    FROM claim_analyses a LEFT JOIN claim_reviews r ON r.analysis_id = a.id
"""


class PostgresAnalyses:
    """Everything is read and written on the primary, except the lists of find().

    A single analysis decides what an expert sees and may do, and the workflow acts on its status, so neither
    may come from a replica that is behind.
    """

    def __init__(self, database: Database):
        self.database = database

    @contextmanager
    def _open(self) -> Iterator[psycopg.Cursor[DictRow]]:
        """Open a transaction on the primary. Leaving the block commits, and an exception rolls everything back."""
        try:
            with self.database.transaction() as db:
                yield db.cursor(row_factory=dict_row)
        except psycopg.Error as exc:
            log.error("Analysis storage failure (%s)", type(exc).__name__)
            raise StorageFailure("analysis_storage_error") from None

    def create(self, analysis: Analysis, events: Sequence[Event] = ()) -> None:
        with self._open() as db:
            db.execute(
                """INSERT INTO claim_analyses (id, submitted_by, status, state, created_at, updated_at, job_status, job_attempts)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (analysis.id, analysis.submitted_by, analysis.status, Jsonb(dump(analysis.state)), analysis.created_at,
                 analysis.updated_at, analysis.job.status, analysis.job.attempts))
            postgres_outbox.write(db, events)

    def get(self, analysis_id: str) -> Analysis | None:
        with self._open() as db:
            row = db.execute(SELECT + "WHERE a.id = %s", (analysis_id,)).fetchone()
        return read(row) if row else None

    def find(self, *, submitted_by: str | None, status: Status | None, limit: int) -> list[Analysis]:
        """A list for an overview. It may come from the replica and then lag behind by the configured seconds at most.

        Nothing is decided from it: opening an analysis and every change read the primary again.
        """
        def select(db: psycopg.Connection) -> list[DictRow]:
            return db.cursor(row_factory=dict_row).execute(
                SELECT + """WHERE (%(submitted_by)s::text IS NULL OR a.submitted_by = %(submitted_by)s)
                              AND (%(status)s::text IS NULL OR a.status = %(status)s)
                            ORDER BY a.created_at DESC LIMIT %(limit)s""",
                {"submitted_by": submitted_by, "status": status, "limit": limit}).fetchall()

        try:
            rows = self.database.read(select)
        except psycopg.Error as exc:
            log.error("Analysis storage failure (%s)", type(exc).__name__)
            raise StorageFailure("analysis_storage_error") from None
        return [read(row) for row in rows]

    def update(self, analysis_id: str, status: Status, *, expected: Status, state: AnalysisState | None = None,
               error: str | None = None, job: Job | None = None, events: Sequence[Event] = (),
               receipt: Receipt | None = None) -> bool:
        with self._open() as db:
            if receipt:
                # The first statement of the transaction. A second delivery of the event stops here and saves nothing.
                marked = db.execute(
                    "INSERT INTO processed_events (consumer, event_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (receipt.consumer, receipt.event_id))
                if marked.rowcount == 0:
                    return False
            changed = db.execute(
                """UPDATE claim_analyses SET status = %s, state = COALESCE(%s, state), error = %s, updated_at = now(),
                          job_status = COALESCE(%s, job_status), job_attempts = COALESCE(%s, job_attempts)
                   WHERE id = %s AND status = %s""",
                (status, Jsonb(dump(state)) if state else None, error, job.status if job else None,
                 job.attempts if job else None, analysis_id, expected))
            if changed.rowcount == 0:
                db.connection.rollback()
                return False
            postgres_outbox.write(db, events)
        return True

    def record_review(self, analysis_id: str, review: Review, events: Sequence[Event] = ()) -> bool:
        with self._open() as db:
            changed = db.execute(
                """UPDATE claim_analyses SET status = 'finalizing', updated_at = now(), job_status = 'pending', job_attempts = 0
                   WHERE id = %s AND status = 'awaiting_review'""",
                (analysis_id,))
            if changed.rowcount == 0:
                return False
            db.execute(
                """INSERT INTO claim_reviews (analysis_id, action, reviewer, decided_at, comment, outcome, amount, currency)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (analysis_id, review.action, review.reviewer, review.decided_at, review.comment, review.outcome, review.amount,
                 review.currency))
            postgres_outbox.write(db, events)
        return True

    def track(self, analysis_id: str, job: Job) -> None:
        with self._open() as db:
            db.execute("UPDATE claim_analyses SET job_status = %s, job_attempts = %s WHERE id = %s",
                       (job.status, job.attempts, analysis_id))

    def processed(self, receipt: Receipt) -> bool:
        with self._open() as db:
            row = db.execute("SELECT 1 FROM processed_events WHERE consumer = %s AND event_id = %s",
                             (receipt.consumer, receipt.event_id)).fetchone()
        return row is not None

    @contextmanager
    def lock(self, analysis_id: str, *, wait: bool = False):
        """PostgreSQL releases the lock with the connection, also when the process dies."""
        try:
            # Its own connection, outside the pool: the lock belongs to the connection and ends with it.
            db = self.database.dedicated(autocommit=True)
        except psycopg.Error:
            raise StorageFailure("analysis_storage_error") from None
        with db:
            yield self._acquire(db, analysis_id, wait)

    @staticmethod
    def _acquire(db: psycopg.Connection, analysis_id: str, wait: bool) -> bool:
        if not wait:
            row = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (analysis_id,)).fetchone()
            return bool(row and row[0])
        try:
            db.execute("SET lock_timeout = '10s'")
            db.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (analysis_id,))
        except psycopg.errors.LockNotAvailable:
            return False
        return True


def read(row: dict[str, Any]) -> Analysis:
    state = load(AnalysisState, row["state"])
    if row["action"]:
        review = {name: row[name] for name in ("action", "reviewer", "decided_at", "comment", "outcome", "amount", "currency")}
        state = replace(state, review=load(Review, review))
    return Analysis(row["id"], row["submitted_by"], row["status"], state, row["created_at"], row["updated_at"], row["error"],
                    Job(row["job_status"], row["job_attempts"]))
