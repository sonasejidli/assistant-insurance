"""JSON catalogs in App/config. Importing this module installs the ones the domain rules need."""

from functools import lru_cache
import json
from pathlib import Path

from App.modules.rag.domain.answers import templates
from App.modules.rag.domain.language.terminology import TERMINOLOGY


CONFIG = Path(__file__).resolve().parents[4] / "config"


def read(name: str):
    return json.loads((CONFIG / name).read_text(encoding="utf-8-sig"))


@lru_cache(maxsize=1)
def source_authority() -> dict:
    return read("source-authority-v1.json")


@lru_cache(maxsize=1)
def verified_release() -> tuple[dict, dict]:
    """Return the trusted question profiles and the verifier policy."""
    return read("verified-release-v1.json"), read("legal-verifier-policy-v2.json")


TERMINOLOGY.load(read("insurance-terminology.json"))
templates.install(read("bot-templates.json"))
