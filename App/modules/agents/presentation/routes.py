"""Routes that start an analysis, show it and take the decision of the expert."""

from collections.abc import Callable
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Path, Query, Request, Response

from App.modules.agents.application.access import Actor, visible
from App.modules.agents.application.serialization import dump
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision
from App.modules.agents.application.use_cases.get_analysis import GetAnalysis
from App.modules.agents.domain.state import Analysis
from App.modules.agents.presentation.schemas import ClaimBody, DecisionBody, StatusFilter, decision_command, submission
from App.shared.presentation.errors import translates_errors


AnalysisId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class Account(Protocol):
    @property
    def email(self) -> str: ...

    @property
    def reviewer(self) -> bool: ...


def summary(analysis: Analysis) -> dict[str, Any]:
    return {"id": analysis.id, "status": analysis.status, "submitted_by": analysis.submitted_by,
            "created_at": analysis.created_at, "updated_at": analysis.updated_at, "job": dump(analysis.job)}


def details(analysis: Analysis) -> dict[str, Any]:
    return {**summary(analysis), "error": analysis.error, **dump(analysis.state)}


class AnalysisRoutes:
    def __init__(self, analyze: AnalyzeClaim, show: GetAnalysis, approve: ApproveDecision,
                 current_account: Callable[[Request], Account]):
        self.analyze = analyze
        self.show = show
        self.approve = approve
        self.current_account = current_account

    def _actor(self, request: Request, response: Response) -> Actor:
        response.headers["Cache-Control"] = "no-store"
        account = self.current_account(request)
        return Actor(account.email, account.reviewer)

    @translates_errors
    def start(self, body: ClaimBody, request: Request, response: Response):
        actor = self._actor(request, response)
        return summary(self.analyze(submission(body), actor))

    @translates_errors
    def recent(self, request: Request, response: Response, status: StatusFilter | None = None,
               limit: Annotated[int, Query(ge=1, le=100)] = 50):
        actor = self._actor(request, response)
        return {"analyses": [summary(item) for item in self.show.recent(actor, status=status, limit=limit)]}

    @translates_errors
    def get(self, analysis_id: AnalysisId, request: Request, response: Response):
        return details(self.show(analysis_id, self._actor(request, response)))

    @translates_errors
    def decide(self, analysis_id: AnalysisId, body: DecisionBody, request: Request, response: Response):
        actor = self._actor(request, response)
        analysis = self.approve(decision_command(analysis_id, body), actor)
        return details(visible(analysis, actor) or analysis)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/claims/analyses")
        router.post("", status_code=202)(self.start)
        router.get("")(self.recent)
        router.get("/{analysis_id}")(self.get)
        # The decision is saved before the answer. A worker makes it final, and the status shows when.
        router.post("/{analysis_id}/decision", status_code=202)(self.decide)
        return router
