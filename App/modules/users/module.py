"""Public interface of the users module. Other code imports only this file."""

from pathlib import Path

from fastapi import APIRouter

from App.modules.users.application.accounts import Accounts
from App.modules.users.infrastructure import migrate
from App.modules.users.infrastructure.postgres_accounts import PostgresAccounts
from App.modules.users.infrastructure.settings import database_url, secure_cookie
from App.modules.users.presentation.routes import AccountRoutes


def check_configuration() -> None:
    """Reject missing settings at startup instead of at the first login."""
    database_url()


def create_router() -> APIRouter:
    return AccountRoutes(Accounts(PostgresAccounts(database_url)), always_secure=secure_cookie).router()


def upgrade_database() -> None:
    migrate.upgrade(database_url())


def import_sqlite(path: Path) -> dict[str, int]:
    return migrate.import_sqlite(database_url(), path)
