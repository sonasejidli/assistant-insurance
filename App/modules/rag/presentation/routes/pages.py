"""The built-in page and the health checks."""

from collections.abc import Callable
import json
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse

from App.modules.rag.domain.answers.templates import ReplyTemplates


PAGE = Path(__file__).resolve().parents[4] / "static" / "index.html"


class PageRoutes:
    def __init__(self, passage_count: Callable[[], int], templates: ReplyTemplates,
                 database_ready: Callable[[], bool] | None = None):
        self.passage_count = passage_count
        self.templates = templates
        self.database_ready = database_ready

    def home(self):
        page = PAGE.read_text(encoding="utf-8")
        templates = json.dumps(self.templates.data).replace("<", "\\u003c")
        return HTMLResponse(page.replace("<!-- bot-templates -->", templates))

    def health(self):
        return {"status": "ok", "chunks": self.passage_count()}

    def alive(self):
        """The process answers. It asks nothing else, so a failing database or index never restarts the container."""
        return {"status": "alive"}

    def ready(self):
        """Whether this instance can take requests.

        Only the index decides that: without it nothing can be answered here. The database is reported and does not
        decide, because questions and search work without it and all instances would turn away at the same moment.
        """
        try:
            self.passage_count()
            index = "ok"
        except Exception:
            index = "unavailable"
        database = "not_checked" if self.database_ready is None else "ok" if self.database_ready() else "unavailable"
        checks = {"index": index, "database": database}
        if index != "ok":
            return JSONResponse({"status": "not_ready", "checks": checks}, status_code=503)
        return {"status": "ready" if database != "unavailable" else "degraded", "checks": checks}

    def router(self) -> APIRouter:
        router = APIRouter()
        router.get("/", include_in_schema=False)(self.home)
        router.get("/health")(self.health)
        router.get("/livez", include_in_schema=False)(self.alive)
        router.get("/readyz", include_in_schema=False)(self.ready)
        return router
