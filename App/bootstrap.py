"""Composition root: connects the modules through their public interfaces."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from App.modules.agents import module as agents
from App.modules.rag import module as rag
from App.modules.users import module as users


def create_app() -> FastAPI:
    question_answering = rag.QuestionAnswering()
    claim_analysis = agents.ClaimAnalysis(find_passages=question_answering.find_passages, current_account=users.current_account())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        users.check_configuration()
        async with question_answering.lifespan(), claim_analysis.lifespan():
            yield

    app = FastAPI(title="Insurance Assistant", lifespan=lifespan)
    app.state.question_answering = question_answering  # lets tests and scripts reach the module behind this app
    app.include_router(users.create_router())
    app.include_router(question_answering.create_router())
    app.include_router(claim_analysis.create_router())
    return app
