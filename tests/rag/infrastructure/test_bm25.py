import unittest

from App.modules.rag.domain.language import lexical
from App.modules.rag.infrastructure.retrieval import bm25
from tests.support import TERMINOLOGY


class BM25Tests(unittest.TestCase):
    def test_bm25_preserves_exact_legal_numbers_and_typed_amounts(self):
        chunks = [
            {"doc": "exact", "text": "Məsuliyyət limiti 5 000 manatdır. Tarif 2,50 faizdir.",
             "metadata": {"clause": "20.0.2", "law_number": "321-IIIQ"}},
            {"doc": "other", "text": "Məsuliyyət limiti 50 000 manatdır. Tarif 25 faizdir.",
             "metadata": {"clause": "20.0.20", "law_number": "322-IIIQ"}},
        ]
        index = bm25.RetrievalBM25.from_chunks(chunks, TERMINOLOGY)
        for question in ("limit 5000 AZN", "tarif 2.5%", "321–IIIQ", "20.0.2 şərti"):
            with self.subTest(question=question):
                tokens, _ = lexical.lexical_query(question, TERMINOLOGY)
                correct, other = index.get_scores(tokens)
                self.assertGreater(correct, other)
        self.assertNotIn("azn:50", index.doc_freqs[1])
        self.assertNotIn("article:20.0.2", index.doc_freqs[1])
