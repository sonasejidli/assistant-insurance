"""Rules for accounts and sessions."""

from dataclasses import dataclass
import re


SESSION_AGE = 7 * 24 * 60 * 60
MIN_PASSWORD_LENGTH = 8
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


@dataclass(frozen=True)
class Account:
    email: str
    reviewer: bool = False  # may decide on analyzed claims


def normalize_email(value) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid_email")
    value = value.strip().lower()
    if not EMAIL.fullmatch(value):
        raise ValueError("invalid_email")
    return value
