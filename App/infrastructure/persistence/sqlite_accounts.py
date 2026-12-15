"""SQLite storage of accounts and sessions."""

from contextlib import closing, contextmanager
import logging
import os
from pathlib import Path
import sqlite3

from App.application.errors import StorageFailure


log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    email TEXT PRIMARY KEY NOT NULL,
    salt BLOB NOT NULL,
    password_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash BLOB PRIMARY KEY NOT NULL,
    email TEXT NOT NULL REFERENCES accounts(email),
    expires_at INTEGER NOT NULL
);
"""


class SqliteAccountStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def add_account(self, email: str, salt: bytes, password_hash: bytes) -> bool:
        inserted = self.db.execute(
            "INSERT INTO accounts VALUES (?, ?, ?) ON CONFLICT(email) DO NOTHING", (email, salt, password_hash),
        )
        return inserted.rowcount != 0

    def credentials(self, email: str) -> tuple[bytes, bytes] | None:
        return self.db.execute("SELECT salt, password_hash FROM accounts WHERE email = ?", (email,)).fetchone()

    def start_session(self, email: str, token_hash: bytes, *, now: int, expires_at: int, replaces: bytes | None) -> None:
        self.db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        if replaces is not None:
            self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (replaces,))
        self.db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash, email, expires_at))
        self.db.commit()

    def session_email(self, token_hash: bytes, *, now: int) -> str | None:
        row = self.db.execute(
            "SELECT email FROM sessions WHERE token_hash = ? AND expires_at > ?", (token_hash, now),
        ).fetchone()
        return row[0] if row else None


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("INSURANCE_ACCOUNTS_DB", "var/accounts.sqlite3"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)
    except BaseException:
        db.close()
        raise
    return db


class SqliteAccounts:
    @contextmanager
    def open(self):
        try:
            with closing(connect()) as db:
                yield SqliteAccountStore(db)
        except (sqlite3.Error, OSError) as exc:
            log.error("Account storage failure (%s)", type(exc).__name__)
            raise StorageFailure("account_storage_error") from None
