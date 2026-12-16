import unittest

from evaluation.verified_adversarial import report, run


class ReleaseControlTests(unittest.TestCase):
    def test_exact_witness_releases_full_and_partial_through_http(self):
        rows = report(run(ids=("W01", "C02", "E01")))["rows"]
        for row in rows:
            with self.subTest(row=row["id"]):
                self.assertTrue(row["passed"], row)
                self.assertEqual(row["verified"], row["mode"])
                self.assertTrue(row["source_references"])
                self.assertTrue(row["retained_claims"])
                self.assertEqual(row["invalid_citations"], 0)
        multipart = next(row for row in rows if row["id"] == "E01")
        self.assertEqual(multipart["coverage"], {"Q1": True, "Q2": False})
        self.assertIn("Q2", multipart["disclosed_parts"])
