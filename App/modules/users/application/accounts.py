"""Email accounts and opaque session tokens."""

import hashlib
import secrets
import time

from App.modules.users.application.ports import AccountRepository, AccountStore
from App.modules.users.domain.accounts import SESSION_AGE, Account
from App.shared.application.errors import Conflict, Unauthenticated


def digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class Accounts:
    def __init__(self, repository: AccountRepository):
        self.repository = repository

    def register(self, email: str, password: str, previous_token: str | None = None) -> str:
        """Create an account and return the token of its first session."""
        salt = secrets.token_bytes(16)
        with self.repository.open() as store:
            if not store.add_account(email, salt, digest(password, salt)):
                raise Conflict("duplicate_email")
            return self._start_session(store, email, previous_token)

    def login(self, email: str, password: str, previous_token: str | None = None) -> str:
        with self.repository.open() as store:
            account = store.credentials(email)
            # An unknown address costs the same hashing time as a wrong password.
            salt, expected = account or (bytes(16), bytes(64))
            if not secrets.compare_digest(digest(password, salt), expected) or account is None:
                raise Unauthenticated("invalid_credentials")
            return self._start_session(store, email, previous_token)

    def session_email(self, token: str | None) -> str:
        if not token:
            raise Unauthenticated("session_required")
        with self.repository.open() as store:
            email = store.session_email(token_digest(token), now=int(time.time()))
        if email is None:
            raise Unauthenticated("session_required")
        return email

    def session_account(self, token: str | None) -> Account:
        email = self.session_email(token)
        with self.repository.open() as store:
            return Account(email, store.is_reviewer(email))

    def set_reviewer(self, email: str, reviewer: bool) -> bool:
        """Return False if there is no such account."""
        with self.repository.open() as store:
            return store.set_reviewer(email.strip().lower(), reviewer)

    @staticmethod
    def _start_session(store: AccountStore, email: str, previous_token: str | None) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        store.start_session(email, token_digest(token), now=now, expires_at=now + SESSION_AGE,
                            replaces=token_digest(previous_token) if previous_token else None)
        return token
