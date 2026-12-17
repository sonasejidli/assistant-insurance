import unittest

from App.modules.rag.domain.answers import citations
from tests.support import TEMPLATES


class CitationTests(unittest.TestCase):
    def test_exact_citations_and_multiple_sources(self):
        hits = [
            {"doc": "law.txt", "text": "First provision", "metadata": {
                "law_name": "Insurance law", "law_number": "999-IIIQ",
                "article": "15-16", "clause": "15-16.0.4"}},
            {"doc": "other.txt", "text": "Second provision"},
        ]
        result = citations.format_answer("First [S1]; second [S2].", hits, templates=TEMPLATES)
        self.assertEqual(result["answer"], "First [S1]; second [S2].")
        self.assertEqual(result["sources"], [{"id": "S1", "document_number": 1, "doc": "law.txt", "law_name": "Insurance law",
            "law_number": "999-IIIQ", "article": "15-16", "clause": "15-16.0.4", "text": "First provision"},
            {"id": "S2", "document_number": 2, "doc": "other.txt", "text": "Second provision"}])
        self.assertEqual(result["warnings"], [])
        self.assertEqual(citations.format_answer("Second [S2].", hits, templates=TEMPLATES)["sources"],
                         [{"id": "S2", "document_number": 2, "doc": "other.txt", "text": "Second provision"}])

    def test_answer_does_not_append_source_metadata(self):
        hits = [{"doc": "ignored.txt", "text": "Unused"},
                {"doc": "law.txt", "text": "Evidence", "metadata": {
                    "law_name": "Sosial sığorta haqqında", "article": "Article 9", "clause": "9.1"}}]
        result = citations.format_answer("Cavab. [S2]\nQayda. [S2]", hits, templates=TEMPLATES)
        self.assertEqual(result["answer"], "Cavab. [S2]\nQayda. [S2]")
        self.assertEqual([source["id"] for source in result["sources"]], ["S2"])
        self.assertEqual(citations.format_answer("Ответ. [S2]", hits, templates=TEMPLATES)["answer"], "Ответ. [S2]")

    def test_full_citations_match_metadata_without_changing_answer(self):
        hits = [{"doc": "law.txt", "text": "Indexed passage", "metadata": {
            "law_name": "Sosial sığorta haqqında", "law_number": "250-IQ",
            "article": "14", "clause": "14.5.1-1.9"}}]
        with_number = "[Sosial sığorta haqqında, No. 250-IQ, Article 14, clause 14.5.1-1.9]"
        without_number = "[ SOSİAL   SIĞORTA HAQQINDA, Article 14, clause 14.5.1-1.9]"
        answer = f"- First {with_number}\n- Second {without_number}\n[other] {with_number}"
        result = citations.format_answer(answer, hits, templates=TEMPLATES)
        self.assertEqual(result["answer"], answer)
        self.assertEqual([source["id"] for source in result["sources"]], ["S1"])
        self.assertEqual(citations.cited_indexes("Answer [S1] [unknown]", hits), [0])
        self.assertIsNone(citations.cited_indexes("Answer [S1] [S2]", hits))
        self.assertIsNone(citations.cited_indexes(with_number, hits + hits))

    def test_invalid_or_missing_source_labels_are_rejected(self):
        hits = [{"doc": "law.txt", "text": "Evidence"}]
        for answer in ("Answer", "Answer [S0]", "Answer [S2]", "Answer [S1][S2]", "Answer [fake]", "Answer [Document 1]", "Answer [s1]", "Answer [S01]"):
            with self.subTest(answer=answer):
                self.assertEqual(citations.format_answer(answer, hits, templates=TEMPLATES),
                                 {"answer": citations.NOT_FOUND, "sources": [], "warnings": []})

    def test_delegated_provision_has_no_automatic_warning(self):
        hits = [{"doc": "law.txt", "text": "Qaydalar müvafiq icra hakimiyyəti orqanı tərəfindən müəyyən edilir."}]
        self.assertEqual(citations.format_answer("Qaydalar ayrıca müəyyən edilir. [S1]", hits, templates=TEMPLATES)["warnings"], [])
