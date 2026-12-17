"""Localised reply templates."""

from typing import Any


def normalize_language(lang: str | None) -> str:
    if lang in ("az", "ru", "en"):
        return lang
    return "az"


class ReplyTemplates:
    """The reply texts of each language. Whoever creates this supplies the data."""

    def __init__(self, data: dict[str, Any]):
        if "az" not in data:
            raise ValueError("The reply templates need Azerbaijani texts")
        self.data = data

    def get_language_block(self, lang: str | None) -> dict[str, Any]:
        return self.data.get(normalize_language(lang), self.data["az"])

    def get_examples(self, lang: str | None) -> list[dict[str, str]]:
        return list(self.get_language_block(lang).get("examples") or [])

    def get_opening(self, lang: str | None) -> dict[str, str]:
        return dict(self.get_language_block(lang).get("opening") or {})

    def get_disclaimer_footer(self, lang: str | None) -> str:
        return str(self.get_language_block(lang).get("disclaimer_footer") or "")

    def get_clarification(self, lang: str | None) -> str:
        return str(self.get_language_block(lang).get("clarification") or "")

    def get_intent_template(self, lang: str | None, intent: str) -> str:
        intents = self.get_language_block(lang).get("intents") or {}
        value = intents.get(intent)
        return str(value or "")

    def limited_answer(self, language: str, points: str = "") -> str:
        texts = self.get_language_block(language)["limited_answer"]
        if points:
            if language == "az":
                return points
            return "\n\n".join((texts["partial"], points, texts["refine"]))
        return "\n\n".join((texts["none"], texts["refine"]))
