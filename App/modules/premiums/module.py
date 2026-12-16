"""Public interface of the premiums module. Other code imports only this file."""

from collections.abc import Callable

from fastapi import APIRouter

from App.modules.premiums.presentation.routes import PremiumRoutes


def create_router(disclaimer: Callable[[str], str]) -> APIRouter:
    """`disclaimer` returns the notice shown under every result in the given language."""
    return PremiumRoutes(disclaimer).router()
