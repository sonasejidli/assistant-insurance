"""The built-in page and the health check."""

import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from App.modules.rag.domain.answers.templates import load_templates
from App.modules.rag.presentation.http import indexed


PAGE = Path(__file__).resolve().parents[4] / "static" / "index.html"
router = APIRouter()


@router.get("/", include_in_schema=False)
def home():
    page = PAGE.read_text(encoding="utf-8")
    templates = json.dumps(load_templates()).replace("<", "\\u003c")
    return HTMLResponse(page.replace("<!-- bot-templates -->", templates))


@router.get("/health")
def health(request: Request):
    return {"status": "ok", "chunks": len(indexed(request).chunks)}
