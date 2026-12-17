"""PostgreSQL storage of accounts and sessions."""

from collections.abc import Callable
from contextlib import contextmanager
import logging

import psycopg

from App.shared.application.errors import StorageFailure


log = logging.getLogger(__name__)
CONNECT_TIMEOUT_SECONDS = 5


class PostgresAccountStore:
    def __init__(self, db: psycopg.Connection):
        self.db = db

    def add_account(self, email: str, salt: bytes, password_hash: bytes) -> bool:
        inserted = self.db.execute(
            "INSERT INTO accounts (email, salt, password_hash) VALUES (%s, %s, %s) ON CONFLICT (email) DO NOTHING",
            (email, salt, password_hash),
        )
        return inserted.rowcount != 0

    def credentials(self, email: str) -> tuple[bytes, bytes] | None:
        return self.db.execute("SELECT salt, password_hash FROM accounts WHERE email = %s", (email,)).fetchone()

    def start_session(self, email: str, token_hash: bytes, *, now: int, expires_at: int, replaces: bytes | None) -> None:
        self.db.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
        if replaces is not None:
            self.db.execute("DELETE FROM sessions WHERE token_hash = %s", (replaces,))
        self.db.execute("INSERT INTO sessions (token_hash, email, expires_at) VALUES (%s, %s, %s)",
                        (token_hash, email, expires_at))

    def session_email(self, token_hash: bytes, *, now: int) -> str | None:
        row = self.db.execute(
            "SELECT email FROM sessions WHERE token_hash = %s AND expires_at > %s", (token_hash, now),
        ).fetchone()
        return row[0] if row else None

    def is_reviewer(self, email: str) -> bool:
        row = self.db.execute("SELECT reviewer FROM accounts WHERE email = %s", (email,)).fetchone()
        return bool(row and row[0])

    def set_reviewer(self, email: str, reviewer: bool) -> bool:
        return self.db.execute("UPDATE accounts SET reviewer = %s WHERE email = %s", (reviewer, email)).rowcount != 0


class PostgresAccounts:
    def __init__(self, url: Callable[[], str]):
        self.url = url

    @contextmanager
    def open(self):
        try:
            # The connection block commits at the end, rolls back on an exception and closes.
            with psycopg.connect(self.url(), connect_timeout=CONNECT_TIMEOUT_SECONDS) as db:
                yield PostgresAccountStore(db)
        except (psycopg.Error, ValueError) as exc:
            log.error("Account storage failure (%s)", type(exc).__name__)
            raise StorageFailure("account_storage_error") from None
