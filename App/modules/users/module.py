"""Public interface of the users module. Other code imports only this file."""

from fastapi import APIRouter

from App.modules.users.application.accounts import Accounts
from App.modules.users.infrastructure.settings import secure_cookie
from App.modules.users.infrastructure.sqlite_accounts import SqliteAccounts
from App.modules.users.presentation.routes import AccountRoutes


def create_router() -> APIRouter:
    return AccountRoutes(Accounts(SqliteAccounts()), always_secure=secure_cookie).router()
