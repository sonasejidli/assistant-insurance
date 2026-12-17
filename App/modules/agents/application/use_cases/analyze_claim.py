"""Start an analysis and run the agents until the expert has to decide."""

from datetime import datetime, timezone
import logging
from uuid import uuid4

from App.modules.agents.application.access import Actor
from App.modules.agents.application.ports import AnalysisRepository, Background, Workflow
from App.modules.agents.domain.claim import Submission
from App.modules.agents.domain.state import Analysis, AnalysisState


log = logging.getLogger(__name__)


class AnalyzeClaim:
    def __init__(self, repository: AnalysisRepository, workflow: Workflow, background: Background):
        self.repository = repository
        self.workflow = workflow
        self.background = background

    def __call__(self, submission: Submission, actor: Actor) -> Analysis:
        now = datetime.now(timezone.utc)
        analysis = Analysis(uuid4().hex, actor.email, "running", AnalysisState(submission), now, now)
        self.repository.create(analysis)
        self.background(lambda: self.run(analysis.id))
        return analysis

    def run(self, analysis_id: str) -> None:
        with self.repository.lock(analysis_id) as acquired:
            analysis = self.repository.get(analysis_id) if acquired else None
            if analysis is None or analysis.status != "running":
                return
            try:
                state = self.workflow.run(analysis_id, analysis.state)
            except Exception as exc:
                log.error("Analysis %s failed (%s)", analysis_id, type(exc).__name__)
                self.repository.update(analysis_id, "failed", expected="running", error=type(exc).__name__)
                self.workflow.forget(analysis_id)
                return
            self.repository.update(analysis_id, "awaiting_review", expected="running", state=state)
