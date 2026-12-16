"""Settings of the users module. They are read on every call."""

import os
from pathlib import Path

from App.shared.infrastructure import environment  # noqa: F401  (loads App/.env)


def accounts_database() -> Path:
    return Path(os.environ.get("INSURANCE_ACCOUNTS_DB", "var/accounts.sqlite3"))


def secure_cookie() -> bool:
    return os.environ.get("INSURANCE_SECURE_COOKIE") == "1"
