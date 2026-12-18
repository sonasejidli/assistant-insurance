"""Find passages for a query without generating an answer."""

from dataclasses import asdict, dataclass, field

from App.modules.rag.application.ports import RetrieverProvider
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.services.search_cache import SearchCache
from App.modules.rag.application.tracing import RequestTracer, event
from App.modules.rag.domain.answers.templates import ReplyTemplates
from App.modules.rag.domain.language.detection import detect_language
from App.modules.rag.domain.language.lexical import article_number
from App.modules.rag.domain.query.resolution import follow_up_clarification
from App.shared.application.errors import InvalidRequest, ServiceUnavailable


@dataclass(frozen=True)
class SearchCommand:
    question: str
    limit: int
    filters: dict = field(default_factory=dict)
    article: str | None = None
    language: str = "auto"
    history: list[str] = field(default_factory=list)
    standalone: bool = False  # asked outside a conversation, so it cannot be a follow-up question


class SearchDocuments:
    def __init__(self, planner: QueryPlanner, tracer: RequestTracer, retriever: RetrieverProvider,
                 templates: ReplyTemplates, cache: SearchCache | None = None):
        self.planner = planner
        self.tracer = tracer
        self.retriever = retriever
        self.templates = templates
        self.cache = cache

    def __call__(self, command: SearchCommand, *, client_request_id: str | None = None) -> dict:
        return self.tracer.run("search_documents", lambda: self.search(command), client_request_id=client_request_id)

    def search(self, command: SearchCommand) -> dict:
        text = command.question.strip()
        if len(text) < 3:
            raise InvalidRequest("Please enter a question of at least 3 characters.")
        direct = bool(command.article or article_number(text))
        resolution = self.planner.resolve_request(text, command.history, direct_article=direct or command.standalone)
        if resolution.standalone is None:
            language = detect_language(text) if command.language == "auto" else command.language
            return {"hits": [], "match_type": "clarification", "score": None, "intent": "clarification",
                    "answer": follow_up_clarification(resolution.original, language, self.templates), "language": language}
        try:
            retriever = self.retriever()
            experiments = self.planner.query_experiments()

            def retrieve() -> dict:
                planned = not direct and any(experiments.values())
                plan = self.planner.plan_query(resolution, command.language, forced=True) if planned else None
                if plan and plan.parts:
                    hits, score, _, _ = self.planner.retrieve_plan(retriever, plan, k=command.limit, filters=command.filters,
                                                                   **experiments)
                else:
                    hits, score = retriever.search(resolution if resolution.standalone != text else text, k=command.limit,
                                                   filters=command.filters, article=command.article)
                return {"hits": hits, "match_type": "article" if direct else "hybrid", "score": None if direct else score}

            if self.cache is None:
                return retrieve()
            # Everything that can change the result: the whole request, how it was resolved and how it will be planned.
            request = [asdict(command), resolution.standalone, list(resolution.context), experiments]
            return self.cache.fetch(lambda: retriever.version, request, retrieve)
        except Exception as exc:
            event("retrieval_error", error_type=type(exc).__name__)
            raise ServiceUnavailable("The search service is temporarily unavailable. Please try again.")
