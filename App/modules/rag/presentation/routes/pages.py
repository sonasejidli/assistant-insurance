"""The built-in page and the health check."""

from collections.abc import Callable
import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from App.modules.rag.domain.answers.templates import ReplyTemplates


PAGE = Path(__file__).resolve().parents[4] / "static" / "index.html"


class PageRoutes:
    def __init__(self, passage_count: Callable[[], int], templates: ReplyTemplates):
        self.passage_count = passage_count
        self.templates = templates

    def home(self):
        page = PAGE.read_text(encoding="utf-8")
        templates = json.dumps(self.templates.data).replace("<", "\\u003c")
        return HTMLResponse(page.replace("<!-- bot-templates -->", templates))

    def health(self):
        return {"status": "ok", "chunks": self.passage_count()}

    def router(self) -> APIRouter:
        router = APIRouter()
        router.get("/", include_in_schema=False)(self.home)
        router.get("/health")(self.health)
        return router
