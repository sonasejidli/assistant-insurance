"""Public interface of the users module. Other code imports only this file."""

from pathlib import Path

from fastapi import APIRouter

from App.modules.users.application.accounts import Accounts
from App.modules.users.infrastructure import migrate
from App.modules.users.infrastructure.postgres_accounts import PostgresAccounts
from App.modules.users.infrastructure.settings import database_url, pool_size, secure_cookie
from App.modules.users.presentation.routes import AccountRoutes, CurrentAccount
from App.shared.infrastructure.postgres import Database


# The connections of this module in this process. They open at the first use.
database = Database(database_url, pool_size=pool_size, name="accounts")


def check_configuration() -> None:
    """Reject missing settings at startup instead of at the first login."""
    database_url()


def create_router() -> APIRouter:
    return AccountRoutes(Accounts(PostgresAccounts(database)), always_secure=secure_cookie).router()


def current_account() -> CurrentAccount:
    return CurrentAccount(Accounts(PostgresAccounts(database)))


def set_reviewer(email: str, reviewer: bool) -> bool:
    return Accounts(PostgresAccounts(database)).set_reviewer(email, reviewer)


def database_ready() -> bool:
    """Whether accounts can be read right now. For the readiness report of the application."""
    return database.ready()


def upgrade_database() -> None:
    migrate.upgrade(database_url())


def import_sqlite(path: Path) -> dict[str, int]:
    return migrate.import_sqlite(database_url(), path)
