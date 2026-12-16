"""Rules for accounts and sessions."""

import re


SESSION_AGE = 7 * 24 * 60 * 60
MIN_PASSWORD_LENGTH = 8
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


def normalize_email(value) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid_email")
    value = value.strip().lower()
    if not EMAIL.fullmatch(value):
        raise ValueError("invalid_email")
    return value
