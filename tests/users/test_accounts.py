"""The account routes, on storage in memory and on a real PostgreSQL server."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
from psycopg import sql

from App.modules.users.application.accounts import Accounts
from App.modules.users.infrastructure import migrate, settings
from App.modules.users.infrastructure.postgres_accounts import PostgresAccounts
from App.modules.users.presentation.routes import COOKIE, AccountRoutes
from App.shared.infrastructure.postgres import Database
from tests.integration import integration
from tests.users.support import MemoryAccounts


PASSWORD = "a valid password"


def client_for(repository):
    app = FastAPI()
    app.include_router(AccountRoutes(Accounts(repository), always_secure=lambda: False).router())
    return TestClient(app)


class AccountBehaviour:
    """Every repository has to pass these."""

    def setUp(self):
        self.repository = self.make_repository()
        self.client = client_for(self.repository)
        self.addCleanup(self.client.close)

    def post(self, path, email, password=PASSWORD):
        return self.client.post(f"/auth/{path}", json={"email": email, "password": password})

    def credentials(self, email):
        with self.repository.open() as store:
            return store.credentials(email)

    def test_new_email_creates_account_and_session(self):
        response = self.post("register", " New@Example.com ")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {"email": "new@example.com"})
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertEqual(self.client.get("/auth/session").json(), {"email": "new@example.com", "reviewer": False})
        salt, password_hash = self.credentials("new@example.com")
        self.assertEqual((len(salt), len(password_hash)), (16, 64))

        self.client.cookies.clear()
        self.assertEqual(self.client.get("/auth/session").status_code, 401)
        self.assertEqual(self.post("login", " NEW@EXAMPLE.COM ", "wrong password").status_code, 401)
        self.assertEqual(self.post("login", " NEW@EXAMPLE.COM ").status_code, 200)
        self.assertIn(COOKIE, self.client.cookies)
        self.assertEqual(self.client.get("/auth/session").json(), {"email": "new@example.com", "reviewer": False})

    def test_the_session_names_reviewers(self):
        self.post("register", "expert@example.com")
        with self.repository.open() as store:
            store.set_reviewer("expert@example.com", True)
        self.assertEqual(self.client.get("/auth/session").json(), {"email": "expert@example.com", "reviewer": True})

    def test_only_normalized_email_can_conflict(self):
        self.assertEqual(self.post("register", "one@example.com").status_code, 201)
        for email in ("one@example.com", " ONE@EXAMPLE.COM "):
            result = self.post("register", email)
            self.assertEqual((result.status_code, result.json()), (409, {"detail": "duplicate_email"}))
        self.assertEqual(self.post("register", "two@example.com").status_code, 201)

    def test_signing_in_again_replaces_the_previous_session(self):
        self.post("register", "one@example.com")
        first = self.client.cookies[COOKIE]
        self.post("login", "one@example.com")
        self.assertNotEqual(self.client.cookies[COOKIE], first)
        self.client.cookies.clear()
        self.client.cookies.set(COOKIE, first)
        self.assertEqual(self.client.get("/auth/session").status_code, 401)

    def test_expired_sessions_end(self):
        self.post("register", "one@example.com")
        with patch("App.modules.users.application.accounts.time.time", return_value=4_000_000_000):
            self.assertEqual(self.client.get("/auth/session").status_code, 401)

    def test_a_failure_rolls_the_whole_registration_back(self):
        with self.assertRaises(RuntimeError), self.repository.open() as store:
            store.add_account("one@example.com", b"salt", b"hash")
            raise RuntimeError
        self.assertIsNone(self.credentials("one@example.com"))


class MemoryAccountTests(AccountBehaviour, unittest.TestCase):
    make_repository = MemoryAccounts

    def test_validation_does_not_echo_credentials(self):
        for email, password in [("invalid", "private-long-value"), ("one@example.com", "short")]:
            with self.subTest(email=email):
                result = self.post("register", email, password)
                self.assertEqual((result.status_code, result.json()), (422, {"detail": "invalid_account_input"}))
                self.assertEqual(self.repository.accounts, {})


class StorageFailureTests(unittest.TestCase):
    def test_an_unreachable_database_is_not_a_duplicate(self):
        url = "postgresql://user:hidden-password@127.0.0.1:1/none"
        with self.assertLogs("App.modules.users.infrastructure.postgres_accounts", "ERROR") as logs:
            result = client_for(PostgresAccounts(Database(lambda: url))).post("/auth/register", json={"email": "a@b.co", "password": PASSWORD})
        self.assertEqual((result.status_code, result.json()), (500, {"detail": "account_storage_error"}))
        self.assertNotIn("hidden-password", "".join(logs.output))

    def test_the_address_is_checked_without_showing_it(self):
        for url in ("", "mysql://user:hidden-password@host/db"):
            with self.subTest(url=url), patch.dict("os.environ", {"DATABASE_URL": url}), self.assertRaises(ValueError) as error:
                settings.database_url()
            self.assertNotIn("hidden-password", str(error.exception))


@integration("DATABASE_TEST_URL")
class PostgresAccountTests(AccountBehaviour, unittest.TestCase):
    def make_repository(self):
        """Give each test its own migrated schema."""
        server, name = os.environ["DATABASE_TEST_URL"], f"test_{uuid4().hex}"
        with psycopg.connect(server, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))

        def drop():
            with psycopg.connect(server, autocommit=True) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
        self.addCleanup(drop)
        self.url = f"{server}{'&' if '?' in server else '?'}options=-csearch_path%3D{name}"
        migrate.upgrade(self.url)
        return PostgresAccounts(Database(lambda: self.url))

    def test_migrating_again_keeps_the_data(self):
        self.post("register", "one@example.com")
        migrate.upgrade(self.url)
        self.assertEqual(self.client.get("/auth/session").status_code, 200)

    def test_sqlite_accounts_keep_their_password_and_session(self):
        memory = MemoryAccounts()
        old = client_for(memory)
        old.post("/auth/register", json={"email": "old@example.com", "password": PASSWORD})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "accounts file.sqlite3")
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE accounts (email TEXT PRIMARY KEY, salt BLOB, password_hash BLOB)")
                db.execute("CREATE TABLE sessions (token_hash BLOB PRIMARY KEY, email TEXT, expires_at INTEGER)")
                db.executemany("INSERT INTO accounts VALUES (?, ?, ?)", [(k, *v) for k, v in memory.accounts.items()])
                db.executemany("INSERT INTO sessions VALUES (?, ?, ?)", [(k, *v) for k, v in memory.sessions.items()])
                db.commit()
            self.assertEqual(migrate.import_sqlite(self.url, path), {"accounts": 1, "sessions": 1})
            self.assertEqual(migrate.import_sqlite(self.url, path), {"accounts": 0, "sessions": 0})
        self.client.cookies.set(COOKIE, old.cookies[COOKIE])
        self.assertEqual(self.client.get("/auth/session").json(), {"email": "old@example.com", "reviewer": False})
        self.assertEqual(self.post("login", "old@example.com").status_code, 200)
