"""Show analyses to the people who may see them."""

from App.modules.agents.application.access import Actor, visible
from App.modules.agents.application.ports import AnalysisRepository
from App.modules.agents.domain.state import Analysis, Status
from App.shared.application.errors import NotFound


class GetAnalysis:
    def __init__(self, repository: AnalysisRepository):
        self.repository = repository

    def __call__(self, analysis_id: str, actor: Actor) -> Analysis:
        analysis = self.repository.get(analysis_id)
        shown = visible(analysis, actor) if analysis else None
        if shown is None:
            raise NotFound("analysis_not_found")
        return shown

    def recent(self, actor: Actor, *, status: Status | None = None, limit: int) -> list[Analysis]:
        found = self.repository.find(submitted_by=None if actor.reviewer else actor.email, status=status, limit=limit)
        return [shown for analysis in found if (shown := visible(analysis, actor))]
