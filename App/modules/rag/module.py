"""Public interface of the question answering module. Other application code imports only this file and prepare_index."""

from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from App.modules.rag.application.services.free_text_answers import FreeTextAnswers
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.services.release_gate import ReleaseGate
from App.modules.rag.application.services.structured_answers import StructuredAnswers
from App.modules.rag.application.tracing import RequestTracer
from App.modules.rag.application.use_cases.ask_question import AskQuestion
from App.modules.rag.application.use_cases.documents import Documents
from App.modules.rag.application.use_cases.search_documents import SearchDocuments
from App.modules.rag.domain.answers.templates import get_disclaimer_footer
from App.modules.rag.infrastructure.cache.redis_cache import open_cache
from App.modules.rag.infrastructure.config import catalogs, settings
from App.modules.rag.infrastructure.llm import gemini
from App.modules.rag.infrastructure.llm.failures import provider_failure
from App.modules.rag.infrastructure.llm.openrouter import OpenRouterModel
from App.modules.rag.infrastructure.persistence.document_files import PdfFiles
from App.modules.rag.infrastructure.retrieval import text_retriever
from App.modules.rag.infrastructure.telemetry.langfuse_export import export_trace
from App.modules.rag.infrastructure.telemetry.startup import startup_stage
from App.modules.rag.presentation.http import check_serializable
from App.modules.rag.presentation.routes.documents import DocumentRoutes
from App.modules.rag.presentation.routes.pages import PageRoutes
from App.modules.rag.presentation.routes.questions import QuestionRoutes
from App.shared.presentation.errors import describe_error


class CurrentRetriever:
    """The retriever opened at startup, or None before that."""

    value = None

    def __call__(self):
        return self.value


current_retriever = CurrentRetriever()
options = settings.answer_options()
language_model = OpenRouterModel()
query_planner = QueryPlanner(language_model, options)
text_answers = FreeTextAnswers(language_model, options)
legal_answers = StructuredAnswers(language_model, gemini, options, provider_failure)
request_tracer = RequestTracer(options, export_trace, describe_error)
gate = ReleaseGate(options, catalogs, check_serializable)
ask_use_case = AskQuestion(
    options=options, planner=query_planner, answer_question=text_answers.answer_question,
    generate_legal_answer=legal_answers.generate_legal_answer, draft_model=gemini, catalogs=catalogs,
    report_failure=provider_failure, tracer=request_tracer, release_gate=gate,
    retriever=current_retriever,
)
document_catalog = Documents(PdfFiles(), current_retriever)

page_routes = PageRoutes(document_catalog.passage_count)
document_routes = DocumentRoutes(document_catalog)
question_routes = QuestionRoutes(ask_use_case, SearchDocuments(query_planner, request_tracer, current_retriever), default_limit=options.top_k)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with startup_stage("application_readiness"):
        if options.verified_release_enabled():
            with startup_stage("verified_release_dependencies"):
                gate.check_configuration()
        score_cache = open_cache(settings.REDIS_URL)
        current_retriever.value = text_retriever.TextRetriever(score_cache=score_cache)
    try:
        yield
    finally:
        current_retriever.value.close()
        if score_cache:
            score_cache.close()


def create_router() -> APIRouter:
    router = APIRouter()
    for routes in (page_routes.router(), document_routes.router(), question_routes.router()):
        router.include_router(routes)
    return router


def disclaimer(language: str) -> str:
    """Return the legal notice in the given language."""
    return get_disclaimer_footer(language)
