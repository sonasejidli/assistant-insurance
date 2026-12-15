"""Localised reply templates."""

from typing import Any

_templates: dict[str, Any] = {}


def install(templates: dict[str, Any]) -> None:
    """Templates are data. The composition root installs them once at startup."""
    _templates.clear()
    _templates.update(templates)


def load_templates() -> dict[str, Any]:
    if not _templates:
        raise RuntimeError("The reply templates are not installed")
    return _templates


def normalize_language(lang: str | None) -> str:
    if lang in ("az", "ru", "en"):
        return lang
    return "az"


def get_language_block(lang: str | None) -> dict[str, Any]:
    templates = load_templates()
    normalized = normalize_language(lang)
    if normalized in templates:
        return templates[normalized]
    return templates["az"]


def get_examples(lang: str | None) -> list[dict[str, str]]:
    return list(get_language_block(lang).get("examples") or [])


def get_opening(lang: str | None) -> dict[str, str]:
    return dict(get_language_block(lang).get("opening") or {})


def get_disclaimer_footer(lang: str | None) -> str:
    return str(get_language_block(lang).get("disclaimer_footer") or "")


def get_clarification(lang: str | None) -> str:
    return str(get_language_block(lang).get("clarification") or "")


def get_intent_template(lang: str | None, intent: str) -> str:
    intents = get_language_block(lang).get("intents") or {}
    value = intents.get(intent)
    return str(value or "")


def limited_answer(language: str, points: str = "") -> str:
    templates = get_language_block(language)["limited_answer"]
    if points:
        if language == "az":
            return points
        return "\n\n".join((templates["partial"], points, templates["refine"]))
    return "\n\n".join((templates["none"], templates["refine"]))
