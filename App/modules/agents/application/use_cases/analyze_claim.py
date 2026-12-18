"""Accept a claim for analysis. A worker process runs the agents."""

from datetime import datetime, timezone
from uuid import uuid4

from App.modules.agents.application.access import Actor
from App.modules.agents.application.ports import AnalysisRepository
from App.modules.agents.domain.claim import Submission
from App.modules.agents.domain.events import ClaimSubmitted
from App.modules.agents.domain.state import Analysis, AnalysisState


class AnalyzeClaim:
    def __init__(self, repository: AnalysisRepository):
        self.repository = repository

    def __call__(self, submission: Submission, actor: Actor) -> Analysis:
        """Save the claim and the event that asks for its analysis together, so that neither exists without the other."""
        now = datetime.now(timezone.utc)
        analysis = Analysis(uuid4().hex, actor.email, "running", AnalysisState(submission), now, now)
        # One claim is one flow, so the id of the analysis also connects its events and log lines.
        self.repository.create(analysis, (ClaimSubmitted(aggregate_id=analysis.id, correlation_id=analysis.id),))
        return analysis
