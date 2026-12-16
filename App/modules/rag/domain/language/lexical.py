"""Tokens, exact values and provision numbers shared by queries and passages."""

import re
import unicodedata

from App.modules.rag.domain.language.azerbaijani import LEMMATIZER, RETRIEVAL_EQUIVALENTS, surface_tokens
from App.modules.rag.domain.language.terminology import TERMINOLOGY


NUMBER = r"\d+(?:-\d+)?(?:\.\d+(?:-\d+)?)*"
ARTICLE_QUERY = re.compile(rf"\b(?:articles?|maddə|стать\w*)\s+({NUMBER})\b|\b({NUMBER})(?:-c[ıiuü])?\s+maddə\w*", re.IGNORECASE)
ARTICLE_LIST = re.compile(rf"\b(?:articles?|maddə(?:lər)?|стать\w*)\s+({NUMBER}(?:\s*(?:,|and\b|və\b|и\b|&)\s*{NUMBER})+)", re.IGNORECASE)
ARTICLE_NUMBER = re.compile(rf"^{NUMBER}$")
EXACT_VALUE = re.compile(
    r"(?<!\w)(?<!\d[.,])(?:"
    r"(?P<law>\d+[ \t]*[-–][ \t]*[ivxlcdm]+q\w*)"
    r"|(?P<clause>\d+(?:-\d+)?(?:\.\d+(?:-\d+)?){2,}|\d+-\d+\.\d+(?:-\d+)?)"
    r"|(?P<number>(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?)"
    r"(?P<unit>[ \t]*(?:%|₼|faiz\w*\b|manat\w*\b|(?:azn|usd|eur|dollar|avro)\b))?"
    r")(?!\w|[.,]\d)",
    re.IGNORECASE,
)


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("\u0307", "")


def tokenize(text: str) -> list[str]:
    return surface_tokens(text)


def concept_token(key: str) -> str:
    return f"insurance_concept_{key}"


def exact_value_tokens(text: str, metadata: dict | None = None) -> tuple[str, list[str]]:
    tokens = []

    def add_value(match: re.Match) -> str:
        if law := match["law"]:
            tokens.append("law:" + re.sub(r"\s+", "", law).replace("–", "-").lower())
        elif clause := match["clause"]:
            tokens.append(f"article:{clause}")
        else:
            value = re.sub(r"\s+", "", match["number"]).replace(",", ".")
            whole, _, fraction = value.partition(".")
            value = (whole.lstrip("0") or "0") + ("." + fraction.rstrip("0") if fraction.rstrip("0") else "")
            unit = (match["unit"] or "").strip().lower()
            tokens.append(f"number:{value}")
            if unit:
                if unit == "%" or unit.startswith("faiz"):
                    unit = "percent"
                elif unit in {"azn", "₼"} or unit.startswith("manat"):
                    unit = "azn"
                else:
                    unit = {"dollar": "usd", "avro": "eur"}.get(unit, unit)
                tokens.append(f"{unit}:{value}")
        # Keep the currency/percentage word available for ordinary lexical matching.
        return " " + (match["unit"] or "") + " "

    surface = EXACT_VALUE.sub(add_value, unicodedata.normalize("NFKC", text))
    for number in article_numbers(text):
        tokens.append(f"article:{number}")
    if metadata:
        for field in ("article", "clause"):
            if number := metadata.get(field):
                tokens.append(f"article:{number}")
        if law_number := metadata.get("law_number"):
            tokens.append("law:" + re.sub(r"\s+", "", law_number).replace("–", "-").lower())
    return surface, list(dict.fromkeys(tokens))


def lexical_tokens(text: str, concepts: set[str] | None = None, *, metadata: dict | None = None) -> list[str]:
    surface, exact_tokens = exact_value_tokens(text, metadata)
    tokens = tokenize(surface)
    variants = []
    for token in tokens:
        lemma = LEMMATIZER.lemmatize(token)
        aliases = (lemma, RETRIEVAL_EQUIVALENTS.get(lemma, lemma))
        variants.extend(alias for alias in dict.fromkeys(aliases) if alias != token)
    if concepts is None:
        concepts = TERMINOLOGY.direct_concepts(text)
    return [*tokens, *variants, *exact_tokens, *(concept_token(key) for key in sorted(concepts))]


def lexical_query(question: str) -> tuple[list[str], list[str]]:
    concepts, groups = TERMINOLOGY.expand(question)
    alternatives = list(dict.fromkeys(key for group in groups for key in group))
    return list(dict.fromkeys(lexical_tokens(question, concepts.union(alternatives)))), alternatives


def expand_query(question: str) -> str:
    query = normalize(question)
    concepts, alternatives = TERMINOLOGY.expand(question)
    concepts.update(key for group in alternatives for key in group)
    additions = [term for key in sorted(concepts) for term in TERMINOLOGY.aliases[key] if normalize(term) not in query]
    return " ".join([question, *additions])


def article_number(question: str) -> str | None:
    numbers = article_numbers(question)
    return numbers[0] if numbers else None


def article_numbers(question: str) -> list[str]:
    stripped = unicodedata.normalize("NFKC", question).strip()
    if ARTICLE_NUMBER.fullmatch(stripped):
        return [stripped]
    matches = [(match.start(), match[1] or match[2]) for match in ARTICLE_QUERY.finditer(stripped)]
    for group in ARTICLE_LIST.finditer(stripped):
        matches.extend((group.start(1) + match.start(), match.group()) for match in re.finditer(NUMBER, group[1]))
    return list(dict.fromkeys(number for _, number in sorted(matches)))
