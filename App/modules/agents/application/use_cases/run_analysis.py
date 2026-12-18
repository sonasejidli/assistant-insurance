"""Run the agents on a submitted claim until the expert has to decide."""

import logging

from App.modules.agents.application.ports import AnalysisRepository, Receipt, Rejected, Unavailable, Workflow
from App.modules.agents.domain.events import AnalysisFailed, Delivery, HumanReviewRequired
from App.modules.agents.domain.state import Job


log = logging.getLogger(__name__)
CONSUMER = "analysis"


class RunAnalysis:
    """Handles ClaimSubmitted. The same event may arrive several times, and only the first one has an effect."""

    def __init__(self, repository: AnalysisRepository, workflow: Workflow):
        self.repository = repository
        self.workflow = workflow

    def __call__(self, delivery: Delivery) -> None:
        event = delivery.event
        analysis_id, receipt = event.aggregate_id, Receipt(CONSUMER, event.event_id)
        with self.repository.lock(analysis_id, wait=True) as acquired:
            if not acquired:
                raise Unavailable("analysis_lock")
            if self.repository.processed(receipt):
                return
            analysis = self.repository.get(analysis_id)
            if analysis is None:
                raise Rejected("analysis_not_found")
            if analysis.status == "failed":
                # Only an operator starts a failed analysis again.
                if not delivery.replayed:
                    raise Rejected("analysis_failed")
                if not self.repository.update(analysis_id, "running", expected="failed", job=Job("running", delivery.attempt)):
                    return
            elif analysis.status != "running":
                return
            else:
                self.repository.track(analysis_id, Job("running", delivery.attempt))
            try:
                # Before the last attempt, an unavailable service stops the run and the progress so far is kept.
                state = self.workflow.run(analysis_id, analysis.state, tolerant=delivery.last)
            except Exception as exc:
                reason = type(exc).__name__
                if not delivery.last:
                    self.repository.track(analysis_id, Job("pending", delivery.attempt))
                    raise
                log.error("Analysis %s failed (%s)", analysis_id, reason)
                failed = AnalysisFailed(aggregate_id=analysis_id, correlation_id=event.correlation_id, stage="analysis", reason=reason)
                self.repository.update(analysis_id, "failed", expected="running", error=reason, job=Job("failed", delivery.attempt),
                                       events=(failed,))
                self.workflow.forget(analysis_id)
                raise Rejected(reason) from None
            # The new status, the next event and the receipt are saved together or not at all.
            waiting = HumanReviewRequired(aggregate_id=analysis_id, correlation_id=event.correlation_id)
            self.repository.update(analysis_id, "awaiting_review", expected="running", state=state,
                                   job=Job("succeeded", delivery.attempt), events=(waiting,), receipt=receipt)
