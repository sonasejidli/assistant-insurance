"""The recommendation of the agents and the decision of the expert. Only the second one takes effect."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from App.modules.agents.domain.claim import ClaimFacts
from App.modules.agents.domain.coverage import Coverage
from App.modules.agents.domain.legal import LegalEvidence
from App.modules.agents.domain.risk import RiskAssessment


Outcome = Literal["approve", "deny", "request_information"]
Action = Literal["approve", "reject", "edit"]


class InvalidReview(ValueError):
    """The review does not lead to a decision."""


@dataclass(frozen=True)
class Recommendation:
    outcome: Outcome | None  # None: the agents cannot recommend anything
    reasons: tuple[str, ...]
    amount: Decimal | None = None
    currency: str | None = None


@dataclass(frozen=True)
class Review:
    """What the expert did. Approving accepts the recommendation, and rejecting closes the case without a decision."""

    action: Action
    reviewer: str
    decided_at: datetime
    comment: str = ""
    outcome: Outcome | None = None
    amount: Decimal | None = None
    currency: str | None = None


@dataclass(frozen=True)
class FinalDecision:
    outcome: Outcome
    decided_at: datetime
    amount: Decimal | None = None
    currency: str | None = None


def recommend(facts: ClaimFacts | None, coverage: Coverage | None, legal: LegalEvidence | None, risks: RiskAssessment | None,
              failed: tuple[str, ...] = ()) -> Recommendation:
    if failed or facts is None or coverage is None or legal is None or risks is None:
        return Recommendation(None, tuple(f"{name}_agent_failed" for name in failed) or ("analysis_incomplete",))
    notes = legal.warnings
    if coverage.status == "not_covered":
        return Recommendation("deny", (*coverage.reasons, *notes))
    if "event_date" in facts.unsupported:
        # The claim names a day that the code cannot read in its quote. Asking the claimant again would not help.
        return Recommendation(None, ("event_date_not_confirmed", *notes))
    if missing := (*(f"missing_{name}" for name in facts.missing_information), *(("missing_documents",) if facts.missing_documents else ())):
        return Recommendation("request_information", (*missing, *notes))
    if coverage.contract == "none":
        return Recommendation("request_information", (*coverage.reasons, *notes))
    if coverage.status == "undetermined":
        return Recommendation(None, (*coverage.reasons, *notes))
    # The agent found a contradiction in the texts themselves. Even a moderate one leaves the amount or the date open.
    if serious := tuple(risk.kind for risk in risks.risks
                        if risk.severity == "high" or (risk.origin == "model" and risk.severity == "medium")):
        return Recommendation(None, (*serious, *notes))
    terms = coverage.terms
    if facts.claimed_amount is None or facts.currency is None or (terms.currency or facts.currency) != facts.currency:
        return Recommendation(None, ("currency_unclear", *notes))
    amount, reasons = facts.claimed_amount, coverage.reasons
    if terms.property_limit is not None and facts.claimed_amount > terms.property_limit:
        # This limit concerns damage to property only. Which part of the claim that is, nobody has established,
        # so no amount is recommended and the expert applies the limit.
        return Recommendation(None, (*reasons, "claim_exceeds_property_limit", *notes))
    read = coverage.unverified
    if read.limit is not None and (read.currency != facts.currency or amount > read.limit):
        # Only the text states this limit and nothing confirms it, so the expert sets the amount.
        return Recommendation(None, (*reasons, "claim_exceeds_unverified_limit", *notes))
    if terms.deductible:
        # Contracts differ on whether it comes off before or after the limit, so the expert applies it.
        reasons = (*reasons, "deductible_not_subtracted")
    return Recommendation("approve", (*reasons, *notes), amount, facts.currency)


def finalize(recommendation: Recommendation, review: Review) -> FinalDecision | None:
    """Return the decision that takes effect, or None when the expert rejected the recommendation."""
    if review.action != "approve" and not review.comment.strip():
        raise InvalidReview("comment_required")
    if review.action == "reject":
        return None
    chosen = review if review.action == "edit" else recommendation
    if chosen.outcome is None:
        raise InvalidReview("outcome_required")
    if chosen.outcome != "approve":
        return FinalDecision(chosen.outcome, review.decided_at)
    if chosen.amount is None or not chosen.amount.is_finite() or chosen.amount <= 0 or not chosen.currency:
        raise InvalidReview("amount_required")
    return FinalDecision(chosen.outcome, review.decided_at, chosen.amount, chosen.currency)
