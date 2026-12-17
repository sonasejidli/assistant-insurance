"""Rules that turn the terms of a contract into a coverage finding."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from App.modules.agents.domain.claim import ClaimFacts


CoverageStatus = Literal["covered", "not_covered", "undetermined"]
ContractSource = Literal["submitted", "insurer_system", "none"]
# Apart from "voluntary", these are the types the index records for laws that concern one type only.
InsuranceType = Literal["voluntary", "compulsory", "occupational", "medical", "social", "agricultural"]


@dataclass(frozen=True)
class PolicyTerms:
    start: date | None = None
    end: date | None = None
    limit: Decimal | None = None
    deductible: Decimal | None = None
    currency: str | None = None


@dataclass(frozen=True)
class Exclusion:
    quote: str
    explanation: str


@dataclass(frozen=True)
class Coverage:
    status: CoverageStatus
    reasons: tuple[str, ...]
    contract: ContractSource
    terms: PolicyTerms = PolicyTerms()
    clause: str | None = None
    exclusions: tuple[Exclusion, ...] = ()
    unsupported: tuple[str, ...] = ()
    insurance_type: InsuranceType | None = None  # None: the contract does not say


def assess_coverage(facts: ClaimFacts, terms: PolicyTerms, *, opinion: CoverageStatus, clause: str | None,
                    exclusions: tuple[Exclusion, ...], contract: ContractSource, unsupported: tuple[str, ...] = (),
                    insurance_type: InsuranceType | None = None) -> Coverage:
    """Combine the agent's reading with the dates. The clause and exclusions are quotes found in the contract."""
    def result(status: CoverageStatus, *reasons: str) -> Coverage:
        return Coverage(status, reasons, contract, terms, clause, exclusions, unsupported, insurance_type)

    if facts.event_date and ((terms.start and facts.event_date < terms.start) or (terms.end and facts.event_date > terms.end)):
        return result("not_covered", "event_outside_policy_period")
    if exclusions:
        return result("not_covered", "exclusion_applies")
    if opinion == "undetermined":
        return result("undetermined", "contract_unclear")
    if clause is None:
        return result("undetermined", "no_supporting_clause")
    if opinion == "not_covered":
        return result("not_covered", "clause_denies_coverage")
    unknown = [name for name, value in (("event_date_unknown", facts.event_date),
                                        ("policy_period_unknown", terms.start and terms.end)) if not value]
    return result("undetermined", *unknown) if unknown else result("covered", "clause_grants_coverage")
