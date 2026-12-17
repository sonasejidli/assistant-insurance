"""Read the packaged corpus from disk."""

import hashlib
import json
import logging
from pathlib import Path
from typing import cast

from App.modules.rag.domain.legal.document_parser import process_document
from App.modules.rag.domain.legal.documents import link_references, version_metadata
from App.modules.rag.infrastructure.config.settings import INDEX_CHUNK_CHARS, STAGED_LEGAL_SOURCES, TEXT_DIR


log = logging.getLogger(__name__)


def read_pdf_pages(path: Path) -> list[str]:
    import pymupdf

    with pymupdf.open(path) as document:
        pages = [cast(str, page.get_text(sort=True)) for page in document]
    missing = sum(not page.strip() for page in pages)
    if missing:
        log.warning("%s has %s pages without extractable text; OCR is required", path.name, missing)
    return pages


def read_document(path: Path) -> str:
    if path.suffix.lower() == ".txt":
        return path.read_text(encoding="utf-8-sig")
    return "\n\n".join(read_pdf_pages(path))


def load_documents(directory: Path, max_chars: int = 1200, *, staged: bool = False) -> list[dict]:
    documents = []
    registry = directory / "manifest.json" if staged else directory.parent / "legal_source_versions.json"
    provenance = json.loads(registry.read_text(encoding="utf-8")) if registry.is_file() else {}
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.suffix.lower() in {".txt", ".pdf"}:
            if staged and path.name not in provenance:
                continue
            content = path.read_bytes()
            version = provenance.get(path.name, {})
            if staged and hashlib.sha256(content).hexdigest() != version.get("version_id"):
                raise ValueError(f"Staged source bytes do not match its manifest: {path.name}")
            pages = read_pdf_pages(path) if path.suffix.lower() == ".pdf" else None
            if staged and pages is not None and version.get("page_ranges"):
                included = {page for first, last in version["page_ranges"] for page in range(first, last+1)}
                pages = [page if i in included else "" for i, page in enumerate(pages, 1)]
            document = process_document("" if pages is not None else read_document(path), path.name, max_chars, pages=pages,
                                        prose_clause_pages=frozenset(version.get("prose_clause_pages", ())) if staged else frozenset())
            version_metadata(document, content, version)
            if staged:
                identity = {"law_name": version["title"], "document_title": version["title"],
                            "legal_document_type": version["legal_type"], "legal_hierarchy": version["legal_type"]}
                document["metadata"].update(identity)
                if version.get("companion"):
                    document["metadata"]["companion"] = version["companion"]
                if version.get("reference_aliases"):
                    document["metadata"]["reference_aliases"] = version["reference_aliases"]
                for chunk in document["chunks"]:
                    chunk["metadata"].update(identity)
                if not document["chunks"]:
                    raise ValueError(f"Staged source has no extracted passages: {path.name}")
            if document["chunks"]:
                documents.append(document)
    if staged and {document["doc"] for document in documents} != provenance.keys():
        raise ValueError("Incomplete staged legal source manifest")
    link_references(documents)
    return documents


class DocumentChunks(list):
    documents: list[dict]


def load_chunks(directory: Path = TEXT_DIR) -> list[dict]:
    documents = load_documents(directory, INDEX_CHUNK_CHARS)
    if STAGED_LEGAL_SOURCES and directory == TEXT_DIR:
        staged = load_documents(directory.parent / "staged_legal", INDEX_CHUNK_CHARS, staged=True)
        if {document["doc"] for document in documents} & {document["doc"] for document in staged}:
            raise ValueError("Staged source names must be distinct from base sources")
        documents.extend(staged)
        link_references(documents)
    chunks = DocumentChunks(chunk for document in documents for chunk in document["chunks"])
    chunks.documents = documents
    if not chunks:
        raise RuntimeError(f"No readable documents found in {directory}")
    log.info("Loaded %d passages from %d indexed documents", len(chunks), len(documents))
    return chunks
