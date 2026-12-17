"""Legal findings that are bound to retrieved passages."""

from dataclasses import dataclass

from App.modules.agents.domain.grounding import quoted
from App.modules.agents.domain.redaction import redact


@dataclass(frozen=True)
class SourceReference:
    """Where a passage comes from. Every field is copied from the index, none from a model."""

    document: str
    passage_id: str | None = None
    law_name: str | None = None
    law_number: str | None = None
    article: str | None = None
    clause: str | None = None
    page: int | None = None
    in_force: bool | None = None  # None: the index does not say


@dataclass(frozen=True)
class Passage:
    reference: SourceReference
    text: str


@dataclass(frozen=True)
class LegalFinding:
    statement: str
    quote: str
    sources: tuple[SourceReference, ...]


@dataclass(frozen=True)
class LegalEvidence:
    findings: tuple[LegalFinding, ...] = ()
    questions: tuple[str, ...] = ()
    rejected_findings: int = 0  # dropped because no passage supports them
    warnings: tuple[str, ...] = ()


def cite(statement: str, quote: str, passage_ids, passages: dict[str, Passage]) -> LegalFinding | None:
    """Keep a finding only with the named passages that exist and contain its quote."""
    sources = tuple(passages[name].reference for name in dict.fromkeys(passage_ids)
                    if name in passages and quoted(quote, [redact(passages[name].text)]))
    return LegalFinding(statement, quote, sources) if sources else None


def legal_warnings(findings: tuple[LegalFinding, ...]) -> tuple[str, ...]:
    if not findings:
        return ("no_legal_sources",)
    states = {source.in_force for finding in findings for source in finding.sources}
    return tuple(name for name, present in (("source_not_in_force", False in states), ("validity_not_verified", None in states)) if present)
