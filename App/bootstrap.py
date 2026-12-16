"""Composition root: connects the modules through their public interfaces."""

from fastapi import FastAPI

from App.modules.premiums import module as premiums
from App.modules.rag import module as rag
from App.modules.users import module as users


def create_app() -> FastAPI:
    app = FastAPI(title="Insurance Assistant", lifespan=rag.lifespan)
    app.include_router(users.create_router())
    app.include_router(rag.create_router())
    app.include_router(premiums.create_router(rag.disclaimer))
    return app
