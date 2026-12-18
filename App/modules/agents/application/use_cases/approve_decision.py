"""Record the decision of the expert. A worker process lets the paused workflow finish."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from App.modules.agents.application.access import Actor, may_review, visible
from App.modules.agents.application.ports import AnalysisRepository
from App.modules.agents.domain.decision import Action, InvalidReview, Outcome, Review, finalize
from App.modules.agents.domain.events import ReviewRecorded
from App.modules.agents.domain.state import Analysis
from App.shared.application.errors import Conflict, Forbidden, InvalidRequest, NotFound


@dataclass(frozen=True)
class DecisionCommand:
    analysis_id: str
    action: Action
    comment: str = ""
    outcome: Outcome | None = None
    amount: Decimal | None = None
    currency: str | None = None


class ApproveDecision:
    def __init__(self, repository: AnalysisRepository):
        self.repository = repository

    def __call__(self, command: DecisionCommand, actor: Actor) -> Analysis:
        analysis = self.repository.get(command.analysis_id)
        if analysis is None or visible(analysis, actor) is None:
            raise NotFound("analysis_not_found")
        if not may_review(analysis, actor):
            raise Forbidden("own_claim" if actor.reviewer else "reviewer_required")
        if analysis.status != "awaiting_review" or analysis.state.recommendation is None:
            raise Conflict("not_awaiting_review")
        review = Review(command.action, actor.email, datetime.now(timezone.utc), command.comment.strip(),
                        command.outcome, command.amount, command.currency)
        try:
            finalize(analysis.state.recommendation, review)
        except InvalidReview as exc:
            raise InvalidRequest(str(exc)) from None
        # The decision and the event that makes it final are saved together. A broker or worker that is away
        # only delays the rest.
        recorded = ReviewRecorded(aggregate_id=analysis.id, correlation_id=analysis.id, action=review.action)
        if not self.repository.record_review(analysis.id, review, (recorded,)):
            raise Conflict("not_awaiting_review")
        return self.repository.get(analysis.id) or analysis
