import unittest

from App.modules.rag.domain.legal import document_parser


class DocumentParserTests(unittest.TestCase):
    def test_long_chunks_prefer_complete_sentence_boundaries(self):
        text = "The policy covers medical expenses. The insurer must review a claim before payment."
        parts = document_parser.split_text(text, 60)
        self.assertEqual(parts, ["The policy covers medical expenses.", "The insurer must review a claim before payment."])
        self.assertEqual(" ".join(parts), text)
        self.assertTrue(all(len(part) <= 60 for part in parts))
        document = document_parser.process_document(text, "policy.txt", max_chars=60)
        self.assertEqual([chunk["text"] for chunk in document["chunks"]], parts)
        with self.assertRaises(ValueError):
            document_parser.split_text(text, 0)

    def test_legal_document_hierarchy_metadata_references_and_notes(self):
        text = """Tibbi sığorta haqqında
AZƏRBAYCAN RESPUBLİKASININ QANUNU
I f ə s i l
Ümumi müddəalar
M a d d ə 1 5 - 1 6 . Müqavilə
15-16.0.4. Bu müqavilə Article 15-3.1 üzrə
tətbiq edilir. [1]
Maddə 15-3. Digər müddəa
15-3.1. Sığorta ödənişi. [2]
Bakı şəhəri, 28 oktyabr 1999-cu il
№ 999-IIIQ
[1] 2020-ci ildə dəyişdirilmişdir.
[2] İkinci dəyişiklik.
"""
        document = document_parser.process_document(text, "law.txt")
        clause = next(chunk for chunk in document["chunks"] if chunk["metadata"]["clause"] == "15-16.0.4")
        self.assertEqual(clause["metadata"]["chapter"], {"number": "I", "title": "Ümumi müddəalar"})
        self.assertEqual(clause["metadata"]["law_name"], "Tibbi sığorta haqqında")
        self.assertEqual(clause["metadata"]["law_number"], "999-IIIQ")
        self.assertEqual(clause["metadata"]["adoption_date"], "28 oktyabr 1999-cu il")
        self.assertEqual(clause["metadata"]["insurance_type"], "medical")
        self.assertEqual(clause["metadata"]["category"], "contract")
        self.assertIn("üzrə tətbiq", clause["text"])
        reference = clause["references"][0]
        self.assertEqual(document["chunks"][reference["target_chunk"]]["metadata"]["clause"], "15-3.1")
        self.assertEqual(clause["note_ids"], ["1"])
        self.assertEqual(document["amendment_notes"]["1"], "2020-ci ildə dəyişdirilmişdir.")
        self.assertNotIn("2020-ci ildə", clause["text"])

    def test_missing_references_remain_unresolved(self):
        document = document_parser.process_document("Maddə 1. Test\n1.1. Article 99.1 applies.", "law.txt")
        self.assertIsNone(document["references"][0]["target_chunk"])

    def test_prefixed_article_marker_and_insurance_type(self):
        document = document_parser.process_document(
            "İcbari sığortalar haqqında\nAZƏRBAYCAN RESPUBLİKASININ QANUNU\n"
            "Maddə 1. Test\n1.1. Birinci.\n[34] Maddə 13. Uçot\n13.1. İkinci.", "law.txt"
        )
        self.assertEqual(document["metadata"]["insurance_type"], "compulsory")
        self.assertTrue(any(chunk["metadata"]["clause"] == "13.1" for chunk in document["chunks"]))
        self.assertEqual(document["amendment_notes"], {})

    def test_named_external_law_is_not_linked_to_local_article(self):
        document = document_parser.process_document(
            "Maddə 1. Test\n1.1. “Başqa qanun” Qanununun 2.1-ci maddəsində.\n"
            "Maddə 2. Test\n2.1. Local provision.", "law.txt"
        )
        self.assertIsNone(document["references"][0]["target_chunk"])

    def test_indented_spaced_article_heading_keeps_later_clauses_with_their_article(self):
        pages = [
            "Maddə 9. Maliyyələşmə\n"
            "   M a d d ə 1 3 . Sığortaçının hüquq və vəzifələri\n"
            "13.2. Sığortaçının vəzifələri:",
            "13.2.3. Tibbi xidmətin haqqını ödəmək.",
        ]
        chunks = document_parser.process_document("", "medical.pdf", pages=pages)["chunks"]
        self.assertEqual(chunks[-1]["metadata"]["article"], "13")
        self.assertEqual(chunks[-1]["metadata"]["clause"], "13.2.3")
        self.assertEqual(chunks[-1]["metadata"]["page_number"], 2)

    def test_regulation_prose_preserves_clause_boundary_and_source_bytes(self):
        pages = ["Qaydalar\n2.1. Şərti məbləğ.\n2.2. Baza sığorta haqqı 50,0 manatdır.", "2.2. Cədvəl xanası."]
        doc = document_parser.process_document("", "tariff.pdf", pages=pages, prose_clause_pages=frozenset({1}))
        prose = next(hit for hit in doc["chunks"] if hit["metadata"].get("clause") == "2.2")
        self.assertEqual(prose["metadata"]["original_text"], "2.2. Baza sığorta haqqı 50,0 manatdır.")
        self.assertEqual(prose["metadata"]["page_number"], 1)
        self.assertIsNone(prose["metadata"]["article_number"])
        self.assertIsNone(doc["chunks"][-1]["metadata"].get("clause"))
