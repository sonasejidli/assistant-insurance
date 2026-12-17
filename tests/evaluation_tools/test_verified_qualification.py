import unittest

from evaluation.verified_qualification import prequalify, redact


class QualificationTests(unittest.TestCase):
    def test_existing_controls_prequalify(self):
        controls = prequalify(None)
        self.assertEqual({key: value["expected_mode"] for key, value in controls.items()},
                         {"R01": "FULL", "R02": "PARTIAL"})

    def test_redaction_excludes_credentials(self):
        self.assertEqual(redact("Bearer abc-123 test@example.com"), "[redacted] [redacted]")
