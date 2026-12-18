"""Legal search through the question answering module, which bootstrap.py passes in."""

from collections.abc import Callable
from contextvars import Context

from App.modules.agents.application.ports import Unavailable
from App.modules.agents.domain.legal import Passage, SourceReference
from App.shared.application.errors import ServiceUnavailable


class RagLegalSearch:
    def __init__(self, find_passages: Callable[[str, int], dict]):
        self.find_passages = find_passages

    def find(self, question: str, limit: int) -> list[Passage]:
        # The retriever runs a graph of its own. In the context of the agent graph, LangGraph would treat it as a
        # part of that graph and save its state with the analysis.
        try:
            result = Context().run(self.find_passages, question, limit)
        except ServiceUnavailable:
            raise Unavailable("legal_search") from None
        return [passage(hit) for hit in result["hits"]]


def passage(hit: dict) -> Passage:
    metadata = hit.get("metadata") or {}
    chapter = metadata.get("chapter") or {}
    article, page = metadata.get("article_number") or metadata.get("article"), metadata.get("page_number")
    return Passage(SourceReference(
        document=hit["doc"], passage_id=metadata.get("chunk_id"), law_name=metadata.get("law_name"),
        law_number=metadata.get("law_number"), article=str(article) if article else None, clause=metadata.get("clause"),
        page=page if isinstance(page, int) else None, in_force=metadata.get("is_current"),
        chapter=chapter.get("title"), title=metadata.get("article_title"), kind=metadata.get("legal_document_type"),
        insurance_type=metadata.get("insurance_type"),
    ), hit["text"])
