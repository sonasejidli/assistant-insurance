"""Settings of the users module. They are read on every call."""

import os

from App.shared.infrastructure import environment  # noqa: F401  (loads App/.env)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    # The messages leave the URL out because it contains the password.
    if not url:
        raise ValueError("DATABASE_URL is not set. Set it to the PostgreSQL address, for example "
                         "postgresql://user:password@postgres:5432/insurance")
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("DATABASE_URL must start with postgresql://")
    return url


def pool_size() -> int:
    """The most connections that this module keeps open in one process. 0 opens one per request, as before pooling."""
    size = int(os.environ.get("DB_POOL_SIZE") or 4)
    if size < 0:
        raise ValueError("DB_POOL_SIZE must not be negative")
    return size


def secure_cookie() -> bool:
    return os.environ.get("INSURANCE_SECURE_COOKIE") == "1"
