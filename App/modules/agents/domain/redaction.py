"""Remove identifiers that a language model does not need. Names cannot be recognized reliably and stay."""

import re


PATTERNS = (
    ("[EMAIL]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("[IBAN]", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")),
    ("[CARD]", re.compile(r"(?<!\d)\d{4}(?:[ -]?\d{4}){3}(?!\d)")),
    ("[PHONE]", re.compile(r"(?<![\d+])(?:\+?994[ -]?\(?\d{2}\)?|\(?0(?:10|12|50|51|55|60|70|77|99)\)?)(?:[ -]?\d){7}(?!\d)")),
    # Identity card numbers, then the seven-character personal code. Number plates have the same form as the code.
    ("[ID]", re.compile(r"\b(?:AZE ?(?:№ ?)?\d{8}|AA ?(?:№ ?)?\d{7})\b")),
    ("[ID]", re.compile(r"(?<![\w-])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{7}(?![\w-])")),
)


def redact(text: str) -> str:
    for label, pattern in PATTERNS:
        text = pattern.sub(label, text)
    return text
