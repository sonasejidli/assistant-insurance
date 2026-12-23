"""Who may see and decide what."""

from dataclasses import dataclass, replace

from App.modules.agents.domain.state import Analysis


@dataclass(frozen=True)
class Actor:
    email: str
    reviewer: bool


def may_review(analysis: Analysis, actor: Actor) -> bool:
    """Nobody decides on a claim they submitted themselves."""
    return actor.reviewer and actor.email != analysis.submitted_by


# Reasons of the coverage finding that only the expert reads, and what the submitter reads in their place.
# Whether the insurer knows a contract number is not told to whoever types that number into a claim.
EXPERT_ONLY = {"policy_not_found": "contract_not_confirmed"}


def visible(analysis: Analysis, actor: Actor) -> Analysis | None:
    """Reviewers see everything. Submitters do not see the risk signals, the notes of the expert or the reasons above."""
    if may_review(analysis, actor):
        return analysis
    if actor.email != analysis.submitted_by:
        return None
    coverage = analysis.state.coverage
    if coverage is not None:
        coverage = replace(coverage, reasons=tuple(dict.fromkeys(EXPERT_ONLY.get(reason, reason) for reason in coverage.reasons)))
    return replace(analysis, error=None, state=replace(analysis.state, coverage=coverage, risks=None, recommendation=None,
                                                       review=None, steps=()))
