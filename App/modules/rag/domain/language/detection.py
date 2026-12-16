"""Best-effort language detection."""

import re


def detect_language(question: str) -> str:
    """Best-effort language detection for UI/templates.

    Supports `az`, `ru`, `en` and defaults to Azerbaijani.
    """

    # Cyrillic => Russian
    if re.search(r"[\u0400-\u04FF]", question):
        return "ru"

    q = question.casefold()

    # Azerbaijani markers / common words
    if (
        re.search(r"[əğıöüşçƏĞİÖÜŞÇ]", question)
        or re.search(
            r"\b(?:salam|salamlar|sığorta|sigorta|icbari|məbləğ|maddə|bənd|necə|hansı|ödən|müavinət|qanun|sağ\s*ol|təşəkkür)\b",
            q,
        )
    ):
        return "az"

    # English markers (ASCII-only messages default to az unless they look English)
    if re.search(
        r"\b(?:hello|hi|hey|good morning|good afternoon|good evening|thanks|thank you|bye|goodbye|see you|who|about you|about yourself|please|what|how|why|where|when|can|could|should|insurance|premiums?|claims?|polic(?:y|ies)|subrogation|law|articles?|clauses?|weather)\b",
        q,
    ):
        return "en"

    return "az"
