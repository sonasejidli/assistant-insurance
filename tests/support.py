"""Fixtures shared by tests in more than one layer."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from App.modules.rag.domain.legal import document_parser
from App.modules.rag.infrastructure.config import catalogs  # noqa: F401  (installs the terminology and templates)
from App.modules.rag.infrastructure.retrieval import qdrant_index, text_retriever


# Tests build small indexes in memory unless they choose another kind of Qdrant.
qdrant_index.APP_ENV, qdrant_index.QDRANT_MODE, qdrant_index.QDRANT_URL, qdrant_index.QDRANT_PATH = "test", "memory", "", ""
def integration(case):
    """Mark tests that need a real Qdrant server at QDRANT_TEST_URL.

    Without an address they are skipped, unless QDRANT_TEST_REQUIRED=1 (as in CI) turns that into a failure.
    """
    if os.getenv("QDRANT_TEST_URL"):
        return case
    if os.getenv("QDRANT_TEST_REQUIRED") == "1":
        def missing(_):
            raise RuntimeError("QDRANT_TEST_REQUIRED=1 but QDRANT_TEST_URL is not set")
        case.setUpClass = classmethod(missing)
        return case
    return unittest.skip("Set QDRANT_TEST_URL to run against a Qdrant server")(case)


UNINDEXED_REQUEST = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
TEST_CONFIGURATION = {"model_repository": "test-model", "dimensions": 2}
SOURCE = """Sığorta haqqında
AZƏRBAYCAN RESPUBLİKASININ QANUNU
Qüvvəyə minmə tarixi: 2024-01-01
I fəsil Ümumi müddəalar
II bölmə Ödəniş qaydaları
Maddə 12. Sığorta ödənişi
12.1.1. Şərt ödənərsə, ödəniş 5 günə edilir. Bu Qanunun 15-3.1-ci maddəsinə əsasən.
Maddə 15-3. İstisnalar
15-3.1. Ödəniş üçün sənəd tələb olunur. Bu Qanunun 12.1.1-ci maddəsi tətbiq edilir.
15-3.2. Məcəllənin müvafiq maddəsinin tələbləri nəzərə alınır.
[1] Redaksiya qeydi.
"""


def indexed(text=SOURCE, name="law.txt"):
    return document_parser.process_document(text, name)


def clause(doc, number):
    return next(hit for hit in doc["chunks"] if hit["metadata"].get("clause") == number)


def make_chunk(doc, article, clause, text, insurance_type, law, title=""):
    return {"doc": doc, "text": text, "metadata": {
        "article": article, "clause": clause, "insurance_type": insurance_type,
        "law_name": law, "law_number": "999-IIIQ" if doc == "medical.pdf" else "111-IQ",
        "article_title": title,
    }}


class RetrieverCase(unittest.TestCase):
    """Provide a retriever over three passages with fixed vectors."""

    def setUp(self):
        self.chunks = [
            make_chunk("medical.pdf", "20", "20.0.2", "Sığorta ödənişi istisna edilir.", "medical", "Tibbi sığorta", "İstisnalar"),
            make_chunk("medical.pdf", "20", "20.0.20", "Başqa müddəa.", "medical", "Tibbi sığorta"),
            make_chunk("other.pdf", "20", "20.0.2", "Sığorta haqqı və tarif.", "compulsory", "İcbari sığorta", "Tarif"),
        ]
        vectors = np.array([[0.2, 0.98], [0.1, 0.99], [1.0, 0.0]], dtype="float32")
        self.embed = Mock(side_effect=lambda texts, kind: vectors if kind == "passage" else np.array([[1.0, 0.0]], dtype="float32"))
        self.load_patch = patch.object(text_retriever, "load_chunks", return_value=self.chunks)
        self.embed_patch = patch.object(text_retriever, "embed", self.embed)
        self.load_patch.start()
        self.embed_patch.start()
        planner = patch.object(text_retriever, "plan_passages", return_value=None)
        planner.start()
        self.addCleanup(planner.stop)
        configuration = patch.object(text_retriever, "embedding_configuration", return_value=TEST_CONFIGURATION)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.addCleanup(self.load_patch.stop)
        self.addCleanup(self.embed_patch.stop)
        self.retriever = text_retriever.TextRetriever()
