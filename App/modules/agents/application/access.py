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


def visible(analysis: Analysis, actor: Actor) -> Analysis | None:
    """Reviewers see everything. Submitters do not see the risk signals or the notes of the expert."""
    if may_review(analysis, actor):
        return analysis
    if actor.email != analysis.submitted_by:
        return None
    return replace(analysis, error=None, state=replace(analysis.state, risks=None, recommendation=None, review=None, steps=()))
