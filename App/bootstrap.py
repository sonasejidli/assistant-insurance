"""Composition root: the only module that connects every layer."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from App.application.services.free_text_answers import FreeTextAnswers
from App.application.services.query_planning import QueryPlanner
from App.application.services.release_gate import ReleaseGate
from App.application.services.structured_answers import StructuredAnswers
from App.application.tracing import RequestTracer
from App.application.use_cases.accounts import Accounts
from App.application.use_cases.ask_question import AskQuestion
from App.application.use_cases.documents import Documents
from App.application.use_cases.search_documents import SearchDocuments
from App.infrastructure.config import catalogs, settings
from App.infrastructure.llm import gemini
from App.infrastructure.llm.failures import provider_failure
from App.infrastructure.llm.openrouter import OpenRouterModel
from App.infrastructure.persistence.document_files import PdfFiles
from App.infrastructure.persistence.sqlite_accounts import SqliteAccounts
from App.infrastructure.retrieval import text_retriever
from App.infrastructure.telemetry.langfuse_export import export_trace
from App.infrastructure.telemetry.startup import startup_stage
from App.presentation.errors import describe_error
from App.presentation.http import check_serializable
from App.presentation.routes import pages
from App.presentation.routes.accounts import AccountRoutes
from App.presentation.routes.documents import DocumentRoutes
from App.presentation.routes.questions import QuestionRoutes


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
)
document_catalog = Documents(PdfFiles())

account_routes = AccountRoutes(Accounts(SqliteAccounts()), always_secure=settings.secure_cookie)
document_routes = DocumentRoutes(document_catalog)
question_routes = QuestionRoutes(ask_use_case, SearchDocuments(query_planner, request_tracer), default_limit=options.top_k)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with startup_stage("application_readiness"):
        if options.verified_release_enabled():
            with startup_stage("verified_release_dependencies"):
                gate.check_configuration()
        app.state.retriever = text_retriever.TextRetriever()
    try:
        yield
    finally:
        app.state.retriever.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Insurance Assistant", lifespan=lifespan)
    app.include_router(account_routes.router())
    app.include_router(pages.router)
    app.include_router(document_routes.router())
    app.include_router(question_routes.router())
    return app
