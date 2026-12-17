"""Composition root: connects the modules through their public interfaces."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from App.modules.rag import module as rag
from App.modules.users import module as users


def create_app() -> FastAPI:
    question_answering = rag.QuestionAnswering()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        users.check_configuration()
        async with question_answering.lifespan():
            yield

    app = FastAPI(title="Insurance Assistant", lifespan=lifespan)
    app.state.question_answering = question_answering  # lets tests and scripts reach the module behind this app
    app.include_router(users.create_router())
    app.include_router(question_answering.create_router())
    return app
