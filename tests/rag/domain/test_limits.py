import unittest

from App.modules.rag.domain.answers import limits


class LimitTests(unittest.TestCase):
    def test_extract_limits_with_citations_and_context(self):
        hit = {"doc": "law.txt", "text": "3 iş günü ərzində 8,000 AZN ödənilir; cərimə 0.1%.",
               "metadata": {"law_name": "Law", "article": "20", "clause": "20.1"}}
        rows = limits.extract_limits([hit])
        self.assertEqual([row["value"] for row in rows], ["3 iş günü", "8,000 AZN", "0.1%"])
        self.assertTrue(all(row["source"]["clause"] == "20.1" for row in rows))
        self.assertIn("ərzində", rows[0]["excerpt"])
