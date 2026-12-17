"""Legal findings that are bound to retrieved passages."""

from dataclasses import dataclass
import re

from App.modules.agents.domain.coverage import InsuranceType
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
    chapter: str | None = None
    title: str | None = None
    kind: str | None = None  # "law", "cabinet_decision" and so on. None: not legislation, for example a textbook
    insurance_type: str | None = None  # None: the law is not limited to one type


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
    excluded_sources: tuple[str, ...] = ()  # found by the search, but not applicable to this type of insurance


def applies(source: SourceReference, insurance_type: InsuranceType | None) -> bool:
    """Whether a source may support a finding on a contract of this type.

    A law on one type of insurance says nothing about the others. Without a known type only the general laws are left.
    The index does not record the scope of decisions and other acts, so those count only when it names their type.
    """
    if source.kind is None:
        return False
    if source.insurance_type is None:
        return source.kind == "law"
    return source.insurance_type == insurance_type


def citation(source: SourceReference) -> str:
    return " ".join(filter(None, (f"“{source.law_name or source.document}”", source.clause or source.article)))


def cite(statement: str, quote: str, passage_ids, passages: dict[str, Passage]) -> LegalFinding | None:
    """Keep a finding only with the named passages that exist and contain its quote."""
    sources = tuple(passages[name].reference for name in dict.fromkeys(passage_ids)
                    if name in passages and quoted(quote, [redact(passages[name].text)]))
    # The names of the passages mean something to the model only.
    readable = re.sub(r"(?<!\w)P\d+(?!\w)", lambda name: citation(passages[name[0]].reference) if name[0] in passages else name[0], statement)
    return LegalFinding(readable, quote, sources) if sources else None


def legal_warnings(findings: tuple[LegalFinding, ...], insurance_type: InsuranceType | None) -> tuple[str, ...]:
    unknown = () if insurance_type else ("insurance_type_unknown",)
    if not findings:
        return (*unknown, "no_legal_sources")
    states = {source.in_force for finding in findings for source in finding.sources}
    return (*unknown, *(name for name, present in (("source_not_in_force", False in states),
                                                   ("validity_not_verified", None in states)) if present))
