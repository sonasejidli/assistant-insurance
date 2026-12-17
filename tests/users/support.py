"""An account repository in memory, for tests that do not need a database."""

from contextlib import contextmanager
from copy import deepcopy


class MemoryAccounts:
    def __init__(self):
        self.accounts, self.sessions, self.reviewers = {}, {}, set()

    @contextmanager
    def open(self):
        saved = deepcopy((self.accounts, self.sessions))
        try:
            yield self
        except BaseException:
            self.accounts, self.sessions = saved
            raise

    def add_account(self, email, salt, password_hash):
        if email in self.accounts:
            return False
        self.accounts[email] = salt, password_hash
        return True

    def credentials(self, email):
        return self.accounts.get(email)

    def start_session(self, email, token_hash, *, now, expires_at, replaces):
        self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now and key != replaces}
        self.sessions[token_hash] = email, expires_at

    def session_email(self, token_hash, *, now):
        email, expires_at = self.sessions.get(token_hash, (None, 0))
        return email if expires_at > now else None

    def is_reviewer(self, email):
        return email in self.reviewers

    def set_reviewer(self, email, reviewer):
        (self.reviewers.add if reviewer else self.reviewers.discard)(email)
        return email in self.accounts
