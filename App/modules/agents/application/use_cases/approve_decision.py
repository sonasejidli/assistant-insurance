"""Record the decision of the expert, then let the paused workflow finish."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import logging

from App.modules.agents.application.access import Actor, may_review, visible
from App.modules.agents.application.ports import AnalysisRepository, Workflow
from App.modules.agents.domain.decision import Action, InvalidReview, Outcome, Review, finalize
from App.modules.agents.domain.state import Analysis
from App.shared.application.errors import Conflict, Forbidden, InvalidRequest, NotFound


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DecisionCommand:
    analysis_id: str
    action: Action
    comment: str = ""
    outcome: Outcome | None = None
    amount: Decimal | None = None
    currency: str | None = None


class ApproveDecision:
    def __init__(self, repository: AnalysisRepository, workflow: Workflow):
        self.repository = repository
        self.workflow = workflow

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
        if not self.repository.record_review(analysis.id, review):
            raise Conflict("not_awaiting_review")
        try:
            self.finish(analysis.id)
        except Exception as exc:
            # The decision is saved. The next start of the application completes it.
            log.error("Analysis %s was decided but not finished (%s)", analysis.id, type(exc).__name__)
        return self.repository.get(analysis.id) or analysis

    def finish(self, analysis_id: str) -> None:
        with self.repository.lock(analysis_id, wait=True) as acquired:
            analysis = self.repository.get(analysis_id) if acquired else None
            if analysis is None or analysis.status != "finalizing" or analysis.state.review is None:
                return
            state = self.workflow.resume(analysis_id, analysis.state.review)
            self.repository.update(analysis_id, "completed" if state.decision else "rejected", expected="finalizing", state=state)
            self.workflow.forget(analysis_id)
