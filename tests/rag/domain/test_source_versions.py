import hashlib
import unittest

from App.modules.rag.domain.legal import documents, provisions


class SourceVersionTests(unittest.TestCase):
    def test_version_registry_is_bound_to_source_bytes_and_temporal_filter(self):
        body = b"Source text"
        document = {"metadata": {}, "chunks": [{"metadata": {}, "doc": "law.txt", "text": "Example"}]}
        provenance = {"version_id": hashlib.sha256(body).hexdigest(), "effective_from": "2023-01-01",
                      "effective_until": "2023-12-31", "source_url": "https://example.test/mandatory"}
        documents.version_metadata(document, body, provenance)
        hit = document["chunks"][0]
        self.assertTrue(provisions.matches_filters(hit, {"as_of": "2023-06-01"}))
        self.assertFalse(provisions.matches_filters(hit, {"as_of": "2024-01-01"}))
        documents.version_metadata(document, body + b" revision", provenance)
        self.assertIsNone(hit["metadata"]["source_url"])
        self.assertFalse(provisions.matches_filters(hit, {"as_of": "2023-06-01"}))
