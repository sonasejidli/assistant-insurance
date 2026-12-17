"""Signals an expert should look at. A signal is a reason to check, never proof of fraud."""

from dataclasses import dataclass
from datetime import date
from typing import Literal

from App.modules.agents.domain.claim import ClaimFacts
from App.modules.agents.domain.coverage import Coverage
from App.modules.agents.domain.legal import LegalEvidence


Severity = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class Risk:
    kind: str
    severity: Severity
    origin: Literal["rule", "model"]
    explanation: str = ""
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class RiskAssessment:
    risks: tuple[Risk, ...] = ()


@dataclass(frozen=True)
class RelatedClaim:
    reference: str
    event_date: date | None = None


def rule_risks(facts: ClaimFacts | None, coverage: Coverage | None, legal: LegalEvidence | None,
               related: tuple[RelatedClaim, ...] = (), *, early_claim_days: int) -> tuple[Risk, ...]:
    """Compare the findings of the other agents. An event this soon after the start of the contract is pointed out."""
    found: list[Risk] = []

    def add(kind: str, severity: Severity, *evidence):
        found.append(Risk(kind, severity, "rule", evidence=tuple(str(item) for item in evidence)))

    if facts:
        if facts.unsupported:
            add("facts_not_in_text", "medium", *facts.unsupported)
        if facts.missing_documents:
            add("documents_not_attached", "medium", *facts.missing_documents)
        if facts.event_date and facts.notification_date and facts.notification_date < facts.event_date:
            add("reported_before_event", "high", facts.notification_date, facts.event_date)
        if facts.event_date and (same_day := [item.reference for item in related if item.event_date == facts.event_date]):
            add("other_claim_for_same_date", "high", *same_day)
    if coverage:
        terms = coverage.terms
        if "event_outside_policy_period" in coverage.reasons and facts:
            add("event_outside_policy_period", "high", facts.event_date, terms.start, terms.end)
        elif facts and facts.event_date and terms.start and (facts.event_date - terms.start).days <= early_claim_days:
            add("event_soon_after_policy_start", "medium", facts.event_date, terms.start)
        if facts and facts.claimed_amount and terms.limit and _same_currency(facts, coverage) and facts.claimed_amount > terms.limit:
            add("claim_exceeds_limit", "medium", facts.claimed_amount, terms.limit)
        if coverage.unsupported:
            add("contract_terms_not_in_text", "medium", *coverage.unsupported)
        if coverage.contract == "submitted":
            add("contract_not_verified", "low")
    if legal:
        for warning in legal.warnings:
            add(warning, "low")
    return tuple(found)


def _same_currency(facts: ClaimFacts, coverage: Coverage) -> bool:
    return facts.currency is not None and facts.currency == coverage.terms.currency
