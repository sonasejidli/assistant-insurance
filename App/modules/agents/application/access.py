"""Who may see and decide what."""

from dataclasses import dataclass, replace

from App.modules.agents.domain.coverage import PolicyTerms
from App.modules.agents.domain.state import Analysis


@dataclass(frozen=True)
class Actor:
    email: str
    reviewer: bool


def may_review(analysis: Analysis, actor: Actor) -> bool:
    """Nobody decides on a claim they submitted themselves."""
    return actor.reviewer and actor.email != analysis.submitted_by


# Reasons of the coverage finding that only the expert reads, and what the submitter reads in their place.
# This keeps the words of the expert from the submitter. It does not keep the fact from them: the finding of a
# number that the insurer knows names the insurer's system as the source of the contract and shows its terms.
EXPERT_ONLY = {"policy_not_found": "contract_not_confirmed"}


def for_submitter(reasons: tuple[str, ...]) -> tuple[str, ...]:
    """The reasons as a submitter reads them. Whatever is written for a submitter may only be given these."""
    return tuple(dict.fromkeys(EXPERT_ONLY.get(reason, reason) for reason in reasons))


def visible(analysis: Analysis, actor: Actor) -> Analysis | None:
    """Reviewers see everything. Submitters do not see the risk signals, the notes of the expert or the reasons above."""
    if may_review(analysis, actor):
        return analysis
    if actor.email != analysis.submitted_by:
        return None
    coverage = analysis.state.coverage
    if coverage is not None:
        coverage = replace(coverage, reasons=for_submitter(coverage.reasons), unverified=PolicyTerms())
    return replace(analysis, error=None, state=replace(analysis.state, coverage=coverage, risks=None, recommendation=None,
                                                       review=None, steps=()))
