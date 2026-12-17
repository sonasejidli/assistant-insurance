"""Check that a value an agent reports really occurs in the text it was given."""

from decimal import Decimal
import re


MIN_QUOTE_CHARS = 3
NUMBER = re.compile(r"(?<!\d)(?:\d{1,3}(?:[   .,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?!\d)")


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def quoted(quote: str | None, texts) -> bool:
    """Tell whether one of the texts contains the quote, ignoring case and line breaks."""
    wanted = _plain(quote or "")
    return len(wanted) >= MIN_QUOTE_CHARS and any(wanted in _plain(text) for text in texts)


def amounts(text: str) -> set[Decimal]:
    """Read the numbers of a text. Both 1.250,50 and 1,250.50 occur in documents."""
    found = set()
    for token in NUMBER.findall(text):
        whole, _, cents = token.rpartition(token[-3]) if re.search(r"[.,]\d\d$", token) else (
            token.rpartition(token[-2]) if re.search(r"[.,]\d$", token) else (token, "", ""))
        found.add(Decimal(f"{re.sub(r'[^0-9]', '', whole)}.{cents or 0}"))
    return found


def quotes_amount(quote: str | None, amount: Decimal, texts) -> bool:
    return quoted(quote, texts) and amount in amounts(quote or "")
