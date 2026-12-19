"""Public interface of the agents module. Other code imports only this file."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, closing
from typing import Any

from fastapi import APIRouter, Request

from App.modules.agents.application.agents.team import AgentTeam
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision
from App.modules.agents.application.use_cases.finish_decision import FinishDecision
from App.modules.agents.application.use_cases.get_analysis import GetAnalysis
from App.modules.agents.application.use_cases.relay_events import RelayEvents
from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.infrastructure import process, settings
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.llm.openrouter import OpenRouterAgentModel
from App.modules.agents.infrastructure.mcp.gateway import McpToolGateway
from App.modules.agents.infrastructure.mcp.servers import load_servers
from App.modules.agents.infrastructure.messaging.consumer import Consumer, Route
from App.modules.agents.infrastructure.messaging.dead_letters import Broker, queue_named
from App.modules.agents.infrastructure.messaging.publisher import RabbitPublisher
from App.modules.agents.infrastructure.messaging.topology import ANALYSIS, FINALIZATION
from App.modules.agents.infrastructure.persistence import migrate
from App.modules.agents.infrastructure.persistence.connection import open_database
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from App.modules.agents.infrastructure.persistence.postgres_outbox import PostgresOutbox
from App.modules.agents.infrastructure.rag.legal_search import RagLegalSearch
from App.modules.agents.infrastructure.resilience.guarded import GuardedModel, GuardedSearch, GuardedTools, Services, breaker
from App.modules.agents.infrastructure.telemetry import logs
from App.modules.agents.infrastructure.telemetry.metrics import Pipeline
from App.modules.agents.infrastructure.telemetry.step_log import log_step
from App.modules.agents.presentation.routes import Account, AnalysisRoutes
from App.shared.infrastructure import llm_tracing


class ClaimAnalysis:
    """The module as the API uses it. Without AGENTS_ENABLED it has no routes.

    The API saves claims and decisions together with their events. It runs no agent and never talks to the broker.
    """

    def __init__(self, *, current_account: Callable[[Request], Account]):
        self.database = open_database()
        repository = PostgresAnalyses(self.database)
        self.routes = AnalysisRoutes(AnalyzeClaim(repository), GetAnalysis(repository), ApproveDecision(repository), current_account)

    @asynccontextmanager
    async def lifespan(self):
        if settings.enabled():
            settings.check()
            load_servers()
        with closing(self.database):
            yield

    def create_router(self) -> APIRouter:
        router = APIRouter()
        if settings.enabled():
            router.include_router(self.routes.router())
        return router


class ClaimWorker:
    """The process that runs the agents. It takes the events from the broker and needs the search of this application."""

    def __init__(self, *, find_passages: Callable[[str, int], dict], resources: Callable[[], AbstractAsyncContextManager[None]]):
        model, search, tools = breaker("model"), breaker("legal_search"), breaker("tools")
        team = AgentTeam(GuardedModel(OpenRouterAgentModel(), model), GuardedSearch(RagLegalSearch(find_passages), search),
                         GuardedTools(McpToolGateway(), tools), log_step, settings.early_claim_days)
        workflow = LangGraphWorkflow(team, checkpoints.open_checkpoints, llm_tracing.callbacks)
        repository = PostgresAnalyses(open_database())
        self.resources = resources
        self.heartbeat = process.Heartbeat(settings.heartbeat_file)
        # It takes the events of the queues named in WORKER_QUEUES, so each queue can get workers of its own.
        self.consumer = Consumer(
            settings.broker_url,
            (Route(ANALYSIS, RunAnalysis(repository, workflow), Services(model, search).retry_after),
             Route(FINALIZATION, FinishDecision(repository, workflow))),
            concurrency=settings.workers, prefetch=settings.prefetch, queues=settings.queues, policy=settings.retry_policy,
            grace=settings.shutdown_seconds, beat=self.heartbeat.beat)

    def run(self) -> None:
        """Work until the process is asked to stop."""
        settings.check()
        settings.check_events()
        load_servers()
        process.serve(self.consumer.run, self.consumer.stop, self.resources)


class EventRelay:
    """The process that publishes the events which the API and the workers saved with their changes."""

    def __init__(self):
        outbox = PostgresOutbox(open_database())
        publisher = RabbitPublisher(settings.broker_url, settings.retry_policy)
        self.heartbeat = process.Heartbeat(settings.heartbeat_file)
        self.pipeline = Pipeline(outbox, Broker(settings.broker_url, settings.retry_policy).depths, settings.metrics_seconds)
        self.loop = process.RelayLoop(RelayEvents(outbox, publisher, settings.outbox_batch), poll=settings.outbox_poll_seconds,
                                      beat=self.heartbeat.beat, report=self.pipeline.report, close=publisher.close)

    def run(self) -> None:
        settings.check_events()
        process.serve(self.loop.run, self.loop.stop)


class Operations:
    """What an operator may look at and do from the command line."""

    def __init__(self):
        self.broker = Broker(settings.broker_url, settings.retry_policy)
        self.outbox = PostgresOutbox(open_database(pooled=False))
        self.pipeline = Pipeline(self.outbox, self.broker.depths, settings.metrics_seconds)

    def status(self) -> dict[str, Any]:
        settings.check_events()
        return self.pipeline.status()

    def dead_letters(self, queue: str, limit: int) -> list[dict[str, Any]]:
        settings.check_events()
        return self.broker.dead(queue_named(queue), limit)

    def replay(self, queue: str, limit: int, event_id: str | None = None) -> int:
        settings.check_events()
        return self.broker.replay(queue_named(queue), limit, event_id)

    def publish_unfinished(self) -> int:
        settings.check_events()
        return self.outbox.publish_unfinished()


def configure_logging() -> None:
    logs.configure()


def heartbeat_age() -> float | None:
    """Seconds since the worker or relay of this container last showed that it works."""
    return process.Heartbeat(settings.heartbeat_file).age()


def upgrade_database() -> None:
    migrate.upgrade(settings.database_url())
    checkpoints.prepare(settings.database_url())
