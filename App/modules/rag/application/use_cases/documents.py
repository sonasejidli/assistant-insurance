"""Browse the indexed documents, their versions, articles and passages."""

from pathlib import PurePath
from urllib.parse import quote

from App.modules.rag.application.ports import DocumentFiles, RetrieverProvider
from App.modules.rag.domain.legal.passages import citation_for, citation_matches, passage_url
from App.modules.rag.domain.legal.pdf_sections import pdf_section_page
from App.shared.application.errors import Conflict, InvalidRequest, NotFound


def base_name(document_name: str) -> str:
    """Versions of one document share the part of the name before "@"."""
    return PurePath(document_name).stem.split("@", 1)[0]


class Documents:
    def __init__(self, files: DocumentFiles, retriever: RetrieverProvider):
        self.files = files
        self.retriever = retriever

    def passage_count(self) -> int:
        return len(self.retriever().chunks)

    def list_documents(self) -> list[dict]:
        return [{"doc": document["doc"], "metadata": document["metadata"]} for document in self.retriever().documents]

    def versions(self, name: str) -> dict:
        versions = [document["doc"] for document in self.retriever().documents if base_name(document["doc"]) == name]
        if not versions:
            raise NotFound("Document not found")
        return {"name": name, "versions": versions}

    def version(self, name: str, version: str) -> dict:
        for document in self.retriever().documents:
            if document["doc"] == version and base_name(version) == name:
                return document
        raise NotFound("Document version not found")

    def resolve_citation(self, title: str, article: str, clause: str) -> dict:
        matches = [(document, index, chunk)
                   for document in self.retriever().documents
                   for index, chunk in enumerate(document["chunks"])
                   if citation_matches(chunk, title, article, clause)]
        if not matches:
            raise NotFound("Passage not found")
        if len(matches) != 1:
            raise Conflict("Citation matches multiple indexed passages")
        document, index, chunk = matches[0]
        return {"source": citation_for(chunk), "url": passage_url(document["doc"], index)}

    def preview(self, filename: str, index: int) -> dict:
        document = self._indexed(filename)
        if not document or index < 0 or index >= len(document["chunks"]):
            raise NotFound("Passage not found")
        chunk = document["chunks"][index]
        page = (chunk.get("metadata") or {}).get("page_number")
        original_url = None
        if PurePath(filename).suffix.lower() == ".pdf":
            if path := self.files.pdf_path(filename):
                if page is None:
                    page = pdf_section_page(chunk, self.files.pdf_pages(path))
                original_url = f"/documents/{quote(filename, safe='')}/pdf"
        pdf_url = f"{original_url}#page={page}" if original_url and page else None
        return {"text": chunk["text"], "source": citation_for(chunk), "page": page,
                "pdf_url": pdf_url, "original_url": original_url}

    def pdf_path(self, filename: str):
        document = self._indexed(filename)
        path = self.files.pdf_path(filename)
        if not document or path is None:
            raise NotFound("PDF not found")
        return path

    def article(self, number: str, filters: dict) -> dict:
        try:
            hits = self.retriever().lookup_article(number, filters)
        except ValueError:
            raise InvalidRequest("Invalid article number")
        if not hits:
            raise NotFound("Article not found")
        return {"article": number, "hits": hits}

    def _indexed(self, filename: str) -> dict | None:
        return next((document for document in self.retriever().documents if document["doc"] == filename), None)
