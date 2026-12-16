import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
from fastapi import HTTPException

from App.modules.rag.infrastructure.persistence import document_files
from App.modules.rag.module import document_routes


class DocumentRouteTests(unittest.TestCase):
    def test_version_view_uses_only_supplied_snapshots(self):
        documents = [{"doc": "law.txt"}, {"doc": "law@2020-01-01.txt"}, {"doc": "other.txt"}]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=SimpleNamespace(documents=documents))))
        self.assertEqual(document_routes.document_versions("law", request)["versions"], ["law.txt", "law@2020-01-01.txt"])
        self.assertEqual(document_routes.document_version("law", "law@2020-01-01.txt", request), documents[1])
        with self.assertRaises(HTTPException):
            document_routes.document_version("law", "other.txt", request)

    def test_citation_resolver_uses_exact_normalized_metadata(self):
        chunk = {"doc": "law.txt", "text": "Original\n indexed text [1].", "metadata": {
            "law_name": "Sosial sığorta haqqında", "law_number": "250-IQ",
            "article": "14", "clause": "14.5.1-1.9"}}
        document = {"doc": "law.txt", "chunks": [chunk]}
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            retriever=SimpleNamespace(documents=[document]))))
        result = document_routes.resolve_citation("  SOSİAL  SIĞORTA HAQQINDA ", " 14 ", "14.5.1-1.9", request)
        self.assertEqual(result["url"], "/documents/law.txt/preview/0")
        self.assertEqual(result["source"]["law_name"], "Sosial sığorta haqqında")
        self.assertEqual(document_routes.preview_document("law.txt", 0, request)["text"], chunk["text"])
        for title, article, clause in [("Other law", "14", "14.5.1-1.9"),
                                       ("Sosial sığorta haqqında", "14", "14.5.5")]:
            with self.subTest(title=title, clause=clause), self.assertRaises(HTTPException) as error:
                document_routes.resolve_citation(title, article, clause, request)
            self.assertEqual(error.exception.status_code, 404)
        document["chunks"].append(dict(chunk))
        with self.assertRaises(HTTPException) as error:
            document_routes.resolve_citation("Sosial sığorta haqqında", "14", "14.5.1-1.9", request)
        self.assertEqual(error.exception.status_code, 409)

    def test_pdf_preview_only_links_unique_exact_page(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = pymupdf.open()
            pdf.new_page().insert_text((50, 50), "Unique provision")
            pdf.new_page().insert_text((50, 50), "Other provision")
            pdf.save(str(Path(directory, "law.pdf")))
            pdf.close()
            document = {"doc": "law.pdf", "chunks": [{"doc": "law.pdf", "text": "Unique provision"},
                                                         {"doc": "law.pdf", "text": "Not present"}]}
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
                retriever=SimpleNamespace(documents=[document]))))
            with patch.object(document_files, "TEXT_DIR", Path(directory)):
                preview = document_routes.preview_document("law.pdf", 0, request)
                self.assertEqual(preview["page"], 1)
                self.assertEqual(preview["pdf_url"], "/documents/law.pdf/pdf#page=1")
                unmatched = document_routes.preview_document("law.pdf", 1, request)
                self.assertIsNone(unmatched["pdf_url"])
                self.assertEqual(unmatched["original_url"], "/documents/law.pdf/pdf")
                with self.assertRaises(HTTPException):
                    document_routes.preview_document("law.pdf", -1, request)
