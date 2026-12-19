"""Composition root: connects the modules through their public interfaces."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from App.modules.agents import module as agents
from App.modules.rag import module as rag
from App.modules.users import module as users


def create_app(framework_telemetry=None) -> FastAPI:
    """framework_telemetry is passed to FastAPI as it is. The entry point uses it to switch that telemetry off."""
    question_answering = rag.QuestionAnswering(database_ready=users.database_ready)
    claim_analysis = agents.ClaimAnalysis(current_account=users.current_account())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        users.check_configuration()
        async with question_answering.lifespan(), claim_analysis.lifespan():
            yield

    app = FastAPI(title="Insurance Assistant", lifespan=lifespan, telemetry=framework_telemetry)
    app.state.question_answering = question_answering  # lets tests and scripts reach the module behind this app
    app.include_router(users.create_router())
    app.include_router(question_answering.create_router())
    app.include_router(claim_analysis.create_router())
    return app


def create_worker() -> agents.ClaimWorker:
    """The process that runs the agents. It gets the search of the question answering module, but serves no requests."""
    question_answering = rag.QuestionAnswering()
    return agents.ClaimWorker(find_passages=question_answering.find_passages, resources=question_answering.lifespan)
