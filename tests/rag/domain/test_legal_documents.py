import unittest

from App.modules.rag.domain.legal import document_parser, documents
from tests.support import clause, indexed, SOURCE


class LegalDocumentTests(unittest.TestCase):
    def test_contextual_header_preserves_verified_hierarchy_and_original(self):
        doc = indexed()
        hit = clause(doc, "12.1.1")
        header = documents.contextual_header(hit)
        self.assertIn("Sənəd: Sığorta haqqında", header)
        self.assertIn("Bölmə: II Ödəniş qaydaları", header)
        self.assertIn("Maddə: 12 — Sığorta ödənişi", header)
        self.assertIn("Bənd: 12.1.1", header)
        self.assertIn("2024-01-01", header)
        self.assertEqual(hit["metadata"]["paragraph_number"], "12.1")
        self.assertTrue(hit["metadata"]["original_text"].startswith("12.1.1."))
        self.assertEqual(doc["original_extracted_pages"], [SOURCE])
        self.assertEqual(doc["amendment_notes"], {"1": "Redaksiya qeydi."})

    def test_quality_flags_do_not_strip_numbering_notes_or_mixed_scripts(self):
        raw = "Maddə 12. Sığorta   закон\n12.1. Tə-\nləb �\n[4] Qeyd\n14\n"
        doc = indexed(raw)
        audit = doc["extraction_audit"][0]
        self.assertEqual(audit["possible_page_number_lines"], ["14"])
        self.assertEqual(audit["possible_broken_words"], 1)
        self.assertEqual(audit["malformed_characters"], 1)
        self.assertTrue(audit["mixed_latin_cyrillic"])
        self.assertEqual(doc["original_extracted_pages"], [raw])

    def test_named_reference_resolves_only_when_identifiable(self):
        a = indexed(SOURCE.replace("Bu Qanunun 15-3.1-ci", "“Başqa sığorta” Qanununun 15-3.1-ci"))
        b = indexed(SOURCE.replace("Sığorta haqqında", "Başqa sığorta haqqında", 1), "other.txt")
        documents.link_references([a])
        self.assertEqual(clause(a, "12.1.1")["legal_references"][0]["resolution_status"], "unresolved")
        documents.link_references([a, b])
        ref = clause(a, "12.1.1")["legal_references"][0]
        self.assertEqual(ref["referenced_document_id"], b["metadata"]["document_id"])
        self.assertEqual(ref["target_passage_ids"], [clause(b, "15-3.1")["metadata"]["chunk_id"]])

    def test_verified_group_reference_can_resolve_children_but_missing_root_cannot(self):
        doc = document_parser.process_document("Maddə 17. Sənədlər\n17.1. Sənədlər.\n17.1.1. Şəxsiyyət sənədi.\n17.2.1. Arayış.\n"
            "Maddə 18. Ödəniş\n18.1. Bu Qanunun 17.1-ci maddəsi və 17.2-ci maddəsi.", "example.txt")
        documents.link_references([doc])
        hits = doc["chunks"]
        source = next(hit for hit in hits if hit["metadata"].get("clause") == "18.1")
        first, second = source["legal_references"]
        self.assertEqual(len(first["target_passage_ids"]), 2)
        self.assertEqual(second["resolution_status"], "unresolved")
