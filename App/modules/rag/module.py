"""Public interface of the question answering module. Other application code imports only this file and prepare_index."""

from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager

from fastapi import APIRouter

from App.modules.rag.application.ports import Cache, Retriever
from App.modules.rag.application.services.free_text_answers import FreeTextAnswers
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.services.release_gate import ReleaseGate
from App.modules.rag.application.services.search_cache import SearchCache
from App.modules.rag.application.services.structured_answers import StructuredAnswers
from App.modules.rag.application.tracing import RequestTracer
from App.modules.rag.application.use_cases.ask_question import AskQuestion
from App.modules.rag.application.use_cases.documents import Documents
from App.modules.rag.application.use_cases.search_documents import SearchCommand, SearchDocuments
from App.modules.rag.infrastructure.cache.redis_cache import open_cache
from App.modules.rag.infrastructure.config import catalogs, settings
from App.modules.rag.infrastructure.llm import gemini
from App.modules.rag.infrastructure.llm.failures import provider_failure
from App.modules.rag.infrastructure.llm.openrouter import OpenRouterModel
from App.modules.rag.infrastructure.persistence.document_files import PdfFiles
from App.modules.rag.infrastructure.retrieval import text_retriever
from App.modules.rag.infrastructure.telemetry.langfuse_export import export_trace
from App.modules.rag.infrastructure.telemetry.metrics import count_search_cache
from App.modules.rag.infrastructure.telemetry.startup import startup_stage
from App.modules.rag.presentation.http import check_serializable
from App.modules.rag.presentation.routes.documents import DocumentRoutes
from App.modules.rag.presentation.routes.pages import PageRoutes
from App.modules.rag.presentation.routes.questions import QuestionRoutes
from App.shared.presentation.errors import describe_error


class CurrentRetriever:
    """Hands out the retriever of one application, which is open between startup and shutdown."""

    def __init__(self):
        self.value: Retriever | None = None

    def __call__(self) -> Retriever:
        if self.value is None:
            raise RuntimeError("The retriever is not open")
        return self.value


class CurrentCache:
    """Hands out the cache of one application while it is open. Without a configured cache there is none."""

    def __init__(self):
        self.value: Cache | None = None

    def __call__(self) -> Cache | None:
        return self.value


class QuestionAnswering:
    """The module as one application uses it. Every application creates its own."""

    def __init__(self, *, database_ready: Callable[[], bool] | None = None):
        self.terminology = catalogs.terminology()
        self.templates = catalogs.reply_templates()
        self.options = settings.answer_options()
        self.current_retriever = CurrentRetriever()
        language_model = OpenRouterModel()
        self.query_planner = QueryPlanner(language_model, self.options, self.terminology)
        self.text_answers = FreeTextAnswers(language_model, self.options)
        self.legal_answers = StructuredAnswers(language_model, gemini, self.options, provider_failure, self.templates)
        self.request_tracer = RequestTracer(self.options, export_trace, describe_error)
        self.gate = ReleaseGate(self.options, catalogs, check_serializable, self.templates)
        self.ask_use_case = AskQuestion(
            options=self.options, planner=self.query_planner, answer_question=self.text_answers.answer_question,
            generate_legal_answer=self.legal_answers.generate_legal_answer, draft_model=gemini, catalogs=catalogs,
            report_failure=provider_failure, tracer=self.request_tracer, release_gate=self.gate,
            retriever=self.current_retriever, templates=self.templates,
        )
        self.current_cache = CurrentCache()
        self.search_cache = SearchCache(self.current_cache, ttl_seconds=settings.SEARCH_CACHE_TTL_SECONDS,
                                        wait_seconds=settings.SEARCH_CACHE_WAIT_SECONDS, release=settings.APP_REVISION,
                                        count=count_search_cache)
        self.search_use_case = SearchDocuments(self.query_planner, self.request_tracer, self.current_retriever, self.templates,
                                               self.search_cache)
        documents = Documents(PdfFiles(), self.current_retriever)

        self.page_routes = PageRoutes(documents.passage_count, self.templates, database_ready)
        self.document_routes = DocumentRoutes(documents)
        self.question_routes = QuestionRoutes(self.ask_use_case, self.search_use_case, default_limit=self.options.top_k)

    def find_passages(self, question: str, limit: int) -> dict:
        """Search for other modules. The passages are in "hits", in the form that /search returns."""
        return self.search_use_case(SearchCommand(question, limit, standalone=True))

    @asynccontextmanager
    async def lifespan(self):
        # Everything registered here is released in reverse order, also when a later step fails.
        with ExitStack() as resources:
            with startup_stage("application_readiness"):
                if self.options.verified_release_enabled():
                    with startup_stage("verified_release_dependencies"):
                        self.gate.check_configuration()
                score_cache = open_cache(settings.REDIS_URL)
                if score_cache:
                    resources.callback(score_cache.close)
                    resources.callback(setattr, self.current_cache, "value", None)
                    self.current_cache.value = score_cache
                retriever = text_retriever.TextRetriever(terminology=self.terminology, score_cache=score_cache)
                resources.callback(retriever.close)
                resources.callback(setattr, self.current_retriever, "value", None)
                self.current_retriever.value = retriever
            yield

    def create_router(self) -> APIRouter:
        router = APIRouter()
        for routes in (self.page_routes.router(), self.document_routes.router(), self.question_routes.router()):
            router.include_router(routes)
        return router
