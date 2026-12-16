"""Interfaces the account use cases need. Infrastructure implements them."""

from contextlib import AbstractContextManager
from typing import Protocol


class AccountStore(Protocol):
    """The storage inside one transaction."""

    def add_account(self, email: str, salt: bytes, password_hash: bytes) -> bool: ...

    def credentials(self, email: str) -> tuple[bytes, bytes] | None: ...

    def start_session(self, email: str, token_hash: bytes, *, now: int, expires_at: int, replaces: bytes | None) -> None: ...

    def session_email(self, token_hash: bytes, *, now: int) -> str | None: ...


class AccountRepository(Protocol):
    """Opens transactions. Leaving the block commits, and an exception rolls everything back."""

    def open(self) -> AbstractContextManager[AccountStore]: ...
