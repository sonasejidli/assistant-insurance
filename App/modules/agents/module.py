"""Public interface of the agents module. Other code imports only this file."""

from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import APIRouter, Request

from App.modules.agents.application.agents.team import AgentTeam
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision
from App.modules.agents.application.use_cases.get_analysis import GetAnalysis
from App.modules.agents.application.use_cases.recover_analyses import RecoverAnalyses
from App.modules.agents.infrastructure import settings
from App.modules.agents.infrastructure.background import ThreadRunner
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.llm.openrouter import OpenRouterAgentModel
from App.modules.agents.infrastructure.mcp.gateway import McpToolGateway
from App.modules.agents.infrastructure.mcp.servers import load_servers
from App.modules.agents.infrastructure.persistence import migrate
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from App.modules.agents.infrastructure.rag.legal_search import RagLegalSearch
from App.modules.agents.infrastructure.telemetry.step_log import log_step
from App.modules.agents.presentation.routes import Account, AnalysisRoutes


class ClaimAnalysis:
    """The module as one application uses it. Without AGENTS_ENABLED it has no routes and starts nothing."""

    def __init__(self, *, find_passages: Callable[[str, int], dict], current_account: Callable[[Request], Account]):
        team = AgentTeam(OpenRouterAgentModel(), RagLegalSearch(find_passages), McpToolGateway(), log_step,
                         settings.early_claim_days)
        workflow = LangGraphWorkflow(team, checkpoints.open_checkpoints)
        repository = PostgresAnalyses(settings.database_url)
        self.runner = ThreadRunner(settings.workers)
        analyze = AnalyzeClaim(repository, workflow, self.runner)
        approve = ApproveDecision(repository, workflow)
        self.recover = RecoverAnalyses(repository, self.runner, analyze, approve)
        self.routes = AnalysisRoutes(analyze, GetAnalysis(repository), approve, current_account)

    @asynccontextmanager
    async def lifespan(self):
        if settings.enabled():
            settings.check()
            load_servers()
            with self.runner.open():
                self.runner(self.recover)
                yield
        else:
            yield

    def create_router(self) -> APIRouter:
        router = APIRouter()
        if settings.enabled():
            router.include_router(self.routes.router())
        return router


def upgrade_database() -> None:
    migrate.upgrade(settings.database_url())
    checkpoints.prepare(settings.database_url())
