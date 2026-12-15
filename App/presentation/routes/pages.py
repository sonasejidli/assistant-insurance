"""The built-in page, the health check and the premium calculator."""

import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from App.application.use_cases import calculate_premium as premium
from App.domain.answers.templates import load_templates
from App.presentation.http import indexed
from App.presentation.schemas import Calculation


PAGE = Path(__file__).resolve().parents[2] / "static" / "index.html"
router = APIRouter()


@router.post("/calculate")
def calculate_premium(calculation: Calculation):
    return premium.calculate_premium(calculation.base_azn, calculation.rate_percent, calculation.language)


@router.get("/", include_in_schema=False)
def home():
    page = PAGE.read_text(encoding="utf-8")
    templates = json.dumps(load_templates()).replace("<", "\\u003c")
    return HTMLResponse(page.replace("<!-- bot-templates -->", templates))


@router.get("/health")
def health(request: Request):
    return {"status": "ok", "chunks": len(indexed(request).chunks)}
