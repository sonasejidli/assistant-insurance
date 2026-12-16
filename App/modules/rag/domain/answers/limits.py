"""Amounts, percentages and periods stated in cited passages."""

import re

from App.modules.rag.domain.legal.passages import citation_for


MEASUREMENT = re.compile(
    r"(?<!\w)(?:\d{1,3}(?:[ ,.]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*"
    r"(?:%|faiz\w*|процент\w*|(?:iş\s+|təqvim\s+|working\s+|calendar\s+|рабоч\w*\s+)?"
    r"(?:gün\w*|ay\w*|il\w*|days?\b|months?\b|years?\b|дн\w*|месяц\w*|лет\b)|"
    r"AZN\b|manat\w*|манат\w*)",
    re.IGNORECASE,
)


def extract_limits(hits: list[dict]) -> list[dict]:
    rows = []
    for hit in hits:
        text = hit["text"]
        for match in MEASUREMENT.finditer(text):
            start = max(0, match.start() - 90)
            end = min(len(text), match.end() + 90)
            rows.append({"value": match.group().strip(), "excerpt": text[start:end].strip(),
                         "source": citation_for(hit)})
    return rows
