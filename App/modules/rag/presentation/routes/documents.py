"""Routes that browse the indexed documents."""

from fastapi import APIRouter
from fastapi.responses import FileResponse

from App.modules.rag.application.use_cases.documents import Documents
from App.modules.rag.presentation.schemas import SearchFilters, Topic, given
from App.shared.presentation.errors import translates_errors


class DocumentRoutes:
    def __init__(self, catalog: Documents):
        self.catalog = catalog

    def documents(self):
        return self.catalog.list_documents()

    @translates_errors
    def document_versions(self, name: str):
        return self.catalog.versions(name)

    @translates_errors
    def document_version(self, name: str, version: str):
        return self.catalog.version(name, version)

    @translates_errors
    def resolve_citation(self, title: str, article: str, clause: str):
        return self.catalog.resolve_citation(title, article, clause)

    @translates_errors
    def preview_document(self, filename: str, index: int):
        return self.catalog.preview(filename, index)

    @translates_errors
    def document_pdf(self, filename: str):
        path = self.catalog.pdf_path(filename)
        return FileResponse(path, media_type="application/pdf", content_disposition_type="inline")

    @translates_errors
    def get_article(self, number: str, insurance_type: str | None = None,
                    law: str | None = None, topic: Topic | None = None):
        filters = given(SearchFilters(insurance_type=insurance_type, law=law, topic=topic))
        return self.catalog.article(number, filters)

    def router(self) -> APIRouter:
        router = APIRouter()
        router.get("/documents")(self.documents)
        router.get("/documents/{name}/versions")(self.document_versions)
        router.get("/documents/{name}/versions/{version}")(self.document_version)
        router.get("/citations/resolve")(self.resolve_citation)
        router.get("/documents/{filename}/preview/{index}")(self.preview_document)
        router.get("/documents/{filename}/pdf")(self.document_pdf)
        router.get("/articles/{number}")(self.get_article)
        return router
