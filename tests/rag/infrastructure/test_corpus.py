import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from App.modules.rag.infrastructure.persistence import corpus
from App.modules.rag.infrastructure.retrieval import text_retriever
from tests.support import TERMINOLOGY


class CorpusTests(unittest.TestCase):
    def test_pdf_text_is_indexed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "law.pdf")
            path.touch()
            with patch.object(corpus, "read_pdf_pages", return_value=[
                "I fəsil Ümumi müddəalar\nMaddə 1. Test\n1.1. Evidence.",
                "Continued evidence.\n1.2. Article 1.1 applies.",
            ]):
                chunks = corpus.load_chunks(Path(directory))
        first, continued, last = chunks[-3:]
        self.assertEqual(continued["metadata"]["page_number"], 2)
        self.assertEqual(continued["metadata"]["clause"], "1.1")
        self.assertEqual(continued["metadata"]["chapter"]["number"], "I")
        self.assertEqual(first["metadata"]["page_number"], 1)
        self.assertEqual(last["metadata"]["original_text"], "1.2. Article 1.1 applies.")
        self.assertEqual(last["references"][0]["target_chunk"], 1)

    def test_loads_text_files_without_inventing_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "policy.txt").write_text("First paragraph.\n\nSecond paragraph.", encoding="utf-8")
            chunks = corpus.load_chunks(Path(directory))
        self.assertEqual([chunk["text"] for chunk in chunks], ["First paragraph.", "Second paragraph."])
        self.assertTrue(all(chunk["metadata"]["page_number"] is None for chunk in chunks))
        self.assertTrue(all(chunk["metadata"]["document_type"] == "txt" for chunk in chunks))

    def test_search_returns_text_document(self):
        chunks = [{"text": "Subrogation is a right of recovery.", "doc": "policy.txt"}]
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", return_value=np.array([[1.0, 0.0]], dtype="float32")
        ), patch.multiple(text_retriever, plan_passages=Mock(return_value=None),
                         embedding_configuration=Mock(return_value={"model_repository": "test", "dimensions": 2})):
            retriever = text_retriever.TextRetriever(terminology=TERMINOLOGY)
            hits, score = retriever.search("What is subrogation?")
        self.assertEqual(hits, chunks)
        self.assertEqual(score, 1.0)

    def test_staged_manifest_excludes_ocr_and_rejects_changed_source_bytes(self):
        with tempfile.TemporaryDirectory() as area:
            directory = Path(area)
            source = directory / "law.txt"
            source.write_text("Maddə 1. Test\n1.1. Qayda.", encoding="utf-8")
            (directory / "unreviewed-ocr.pdf").write_bytes(b"not indexed")
            manifest = {"law.txt": {"title": "Example", "legal_type": "law", "version_id": hashlib.sha256(source.read_bytes()).hexdigest()}}
            (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual([row["doc"] for row in corpus.load_documents(directory, staged=True)], ["law.txt"])
            source.write_text("changed", encoding="utf-8")
            with self.assertRaises(ValueError):
                corpus.load_documents(directory, staged=True)
