"""JSON catalogs in App/config. Nothing is read until one of these functions is called."""

from functools import lru_cache
import json
from pathlib import Path

from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.modules.rag.domain.language.terminology import InsuranceTerminology


CONFIG = Path(__file__).resolve().parents[4] / "config"


def read(name: str):
    return json.loads((CONFIG / name).read_text(encoding="utf-8-sig"))


def terminology() -> InsuranceTerminology:
    return InsuranceTerminology(read("insurance-terminology.json"))


def reply_templates() -> ReplyTemplates:
    return ReplyTemplates(read("bot-templates.json"))


@lru_cache(maxsize=1)
def source_authority() -> dict:
    return read("source-authority-v1.json")


@lru_cache(maxsize=1)
def verified_release() -> tuple[dict, dict]:
    """Return the trusted question profiles and the verifier policy."""
    return read("verified-release-v1.json"), read("legal-verifier-policy-v2.json")
