"""Original PDF files of indexed documents."""

from pathlib import Path
from typing import cast

from App.modules.rag.infrastructure.config.settings import STAGED_LEGAL_SOURCES, TEXT_DIR


class PdfFiles:
    def pdf_path(self, filename: str) -> Path | None:
        roots = [TEXT_DIR]
        if STAGED_LEGAL_SOURCES:
            roots.append(TEXT_DIR.parent / "staged_legal")
        for root in roots:
            path = (root / filename).resolve()
            if path.suffix.lower() == ".pdf" and path.parent == root.resolve() and path.is_file():
                return path
        return None

    def pdf_pages(self, path: Path) -> list[str]:
        import pymupdf

        with pymupdf.open(path) as pdf:
            return [cast(str, page.get_text(sort=True)) for page in pdf]
