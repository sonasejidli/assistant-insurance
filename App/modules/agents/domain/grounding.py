"""Check that a value an agent reports really occurs in the text it was given."""

from datetime import date
from decimal import Decimal
import re


MIN_QUOTE_CHARS = 3
WRITTEN_DATE = re.compile(r"(?<!\d)(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})(?!\d)")
# How Azerbaijani, English and Russian texts begin the names of the twelve months.
MONTHS = ("yanvar|january|январ", "fevral|february|феврал", "mart|march|март", "aprel|april|апрел", "may|май|мая|мае",
          "iyun|june|июн", "iyul|july|июл", "avqust|august|август", "sentyabr|september|сентябр", "oktyabr|october|октябр",
          "noyabr|november|ноябр", "dekabr|december|декабр")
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


def quotes_date(quote: str | None, day: date, texts) -> bool:
    """Tell whether the quote stands in a text and holds the day.

    A date written in numbers has to be that day, day first or year first. Otherwise the day and the year have to
    be among the numbers of the quote and a word of it has to begin with the name of the month. Anything else, a
    year of two digits or a month written another way for example, is not read.
    """
    if not quoted(quote, texts):
        return False
    plain = _plain(quote or "").replace("\u0307", "")  # the dot that folding the case of "İ" leaves behind
    written = [tuple(map(int, found)) for found in WRITTEN_DATE.findall(plain)]
    if written:
        return bool({(day.day, day.month, day.year), (day.year, day.month, day.day)} & set(written))
    numbers = {int(number) for number in re.findall(r"\d+", plain)}
    month = re.search(rf"(?<![^\W\d_])(?:{MONTHS[day.month - 1]})", plain)
    return bool(month) and day.day in numbers and day.year in numbers
