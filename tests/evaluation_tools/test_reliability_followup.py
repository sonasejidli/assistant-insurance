import unittest

from evaluation.evaluate_reliability_followup import claim_probes
from evaluation.prepare_staged_sources import health_excerpt


class ReliabilityFollowupTests(unittest.TestCase):
    def test_guard_detects_units_deadline_qualifiers_and_wrong_article_binding(self):
        probes = claim_probes()
        self.assertTrue(all(row["guarded"] == row["expected_binding"] for row in probes))
        self.assertGreater(sum(row["baseline"] != row["expected_binding"] for row in probes), 0)

    def test_health_html_extraction_does_not_mix_struck_provisions(self):
        raw = ("<body><p>Madd&#601; 53. H&#601;kim sirri</p><p>Qayda <s>repealed</s> saxlan&#305;l&#305;r.</p>"
               "<p>Madd&#601; 54. Next</p></body>").encode("cp1251")
        self.assertNotIn("repealed", health_excerpt(raw))
        self.assertNotIn("Next", health_excerpt(raw))
