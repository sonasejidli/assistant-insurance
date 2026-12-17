"""PostgreSQL storage of analyses and of the decisions made on them."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
import logging
from typing import Any, LiteralString

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from App.modules.agents.application.serialization import dump, load
from App.modules.agents.domain.decision import Review
from App.modules.agents.domain.state import Analysis, AnalysisState, Status
from App.shared.application.errors import StorageFailure


log = logging.getLogger(__name__)
CONNECT_TIMEOUT_SECONDS = 5
SELECT: LiteralString = """
    SELECT a.*, r.action, r.reviewer, r.decided_at, r.comment, r.outcome, r.amount, r.currency
    FROM claim_analyses a LEFT JOIN claim_reviews r ON r.analysis_id = a.id
"""


class PostgresAnalyses:
    def __init__(self, url: Callable[[], str]):
        self.url = url

    @contextmanager
    def _open(self) -> Iterator[psycopg.Cursor[DictRow]]:
        """Open a transaction. Leaving the block commits, and an exception rolls everything back."""
        try:
            with psycopg.connect(self.url(), connect_timeout=CONNECT_TIMEOUT_SECONDS) as db:
                yield db.cursor(row_factory=dict_row)
        except psycopg.Error as exc:
            log.error("Analysis storage failure (%s)", type(exc).__name__)
            raise StorageFailure("analysis_storage_error") from None

    def create(self, analysis: Analysis) -> None:
        with self._open() as db:
            db.execute(
                "INSERT INTO claim_analyses (id, submitted_by, status, state, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s)",
                (analysis.id, analysis.submitted_by, analysis.status, Jsonb(dump(analysis.state)), analysis.created_at,
                 analysis.updated_at))

    def get(self, analysis_id: str) -> Analysis | None:
        with self._open() as db:
            row = db.execute(SELECT + "WHERE a.id = %s", (analysis_id,)).fetchone()
        return read(row) if row else None

    def find(self, *, submitted_by: str | None, status: Status | None, limit: int) -> list[Analysis]:
        with self._open() as db:
            rows = db.execute(
                SELECT + """WHERE (%(submitted_by)s::text IS NULL OR a.submitted_by = %(submitted_by)s)
                              AND (%(status)s::text IS NULL OR a.status = %(status)s)
                            ORDER BY a.created_at DESC LIMIT %(limit)s""",
                {"submitted_by": submitted_by, "status": status, "limit": limit}).fetchall()
        return [read(row) for row in rows]

    def update(self, analysis_id: str, status: Status, *, expected: Status, state: AnalysisState | None = None,
               error: str | None = None) -> bool:
        with self._open() as db:
            changed = db.execute(
                """UPDATE claim_analyses SET status = %s, state = COALESCE(%s, state), error = %s, updated_at = now()
                   WHERE id = %s AND status = %s""",
                (status, Jsonb(dump(state)) if state else None, error, analysis_id, expected))
        return changed.rowcount == 1

    def record_review(self, analysis_id: str, review: Review) -> bool:
        with self._open() as db:
            changed = db.execute(
                "UPDATE claim_analyses SET status = 'finalizing', updated_at = now() WHERE id = %s AND status = 'awaiting_review'",
                (analysis_id,))
            if changed.rowcount == 0:
                return False
            db.execute(
                """INSERT INTO claim_reviews (analysis_id, action, reviewer, decided_at, comment, outcome, amount, currency)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (analysis_id, review.action, review.reviewer, review.decided_at, review.comment, review.outcome, review.amount,
                 review.currency))
        return True

    def unfinished(self) -> list[tuple[str, Status]]:
        with self._open() as db:
            rows = db.execute("SELECT id, status FROM claim_analyses WHERE status IN ('running', 'finalizing') ORDER BY created_at")
            return [(row["id"], row["status"]) for row in rows]

    @contextmanager
    def lock(self, analysis_id: str, *, wait: bool = False):
        """PostgreSQL releases the lock with the connection, also when the process dies."""
        try:
            db = psycopg.connect(self.url(), connect_timeout=CONNECT_TIMEOUT_SECONDS, autocommit=True)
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
    return Analysis(row["id"], row["submitted_by"], row["status"], state, row["created_at"], row["updated_at"], row["error"])
