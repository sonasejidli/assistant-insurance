"""Let the paused workflow finish with the decision that the expert recorded."""

import logging

from App.modules.agents.application.ports import AnalysisRepository, Receipt, Rejected, Unavailable, Workflow
from App.modules.agents.domain.events import AnalysisFailed, DecisionFinalized, Delivery
from App.modules.agents.domain.state import Job


log = logging.getLogger(__name__)
CONSUMER = "finalization"


class FinishDecision:
    """Handles ReviewRecorded. The decision itself is already saved, so a failure here never loses it."""

    def __init__(self, repository: AnalysisRepository, workflow: Workflow):
        self.repository = repository
        self.workflow = workflow

    def __call__(self, delivery: Delivery) -> None:
        event = delivery.event
        analysis_id, receipt = event.aggregate_id, Receipt(CONSUMER, event.event_id)
        with self.repository.lock(analysis_id, wait=True) as acquired:
            if not acquired:
                raise Unavailable("analysis_lock")
            analysis = self.repository.get(analysis_id)
            if analysis is None:
                raise Rejected("analysis_not_found")
            if self.repository.processed(receipt) or analysis.status != "finalizing" or analysis.state.review is None:
                if analysis.status in ("completed", "rejected"):
                    # A stop may have come between saving the result and deleting the progress.
                    self.workflow.forget(analysis_id)
                return
            self.repository.track(analysis_id, Job("running", delivery.attempt))
            try:
                state = self.workflow.resume(analysis_id, analysis.state.review)
            except Exception as exc:
                reason = type(exc).__name__
                if not delivery.last:
                    self.repository.track(analysis_id, Job("pending", delivery.attempt))
                    raise
                # The status stays, so that an operator can send the event again and the decision takes effect then.
                log.error("Analysis %s was decided but not finished (%s)", analysis_id, reason)
                failed = AnalysisFailed(aggregate_id=analysis_id, correlation_id=event.correlation_id, stage="finalization",
                                        reason=reason)
                self.repository.update(analysis_id, "finalizing", expected="finalizing", error=reason,
                                       job=Job("failed", delivery.attempt), events=(failed,))
                raise Rejected(reason) from None
            status = "completed" if state.decision else "rejected"
            final = DecisionFinalized(aggregate_id=analysis_id, correlation_id=event.correlation_id, status=status)
            self.repository.update(analysis_id, status, expected="finalizing", state=state, job=Job("succeeded", delivery.attempt),
                                   events=(final,), receipt=receipt)
            self.workflow.forget(analysis_id)
