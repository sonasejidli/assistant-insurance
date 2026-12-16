import unittest

from App.modules.rag.application.services.evidence import assemble_evidence
from App.modules.rag.application.services.structured_answers import Claim
from App.modules.rag.domain.answers.claims import uncovered_group_parts
from App.modules.rag.domain.legal import documents
from App.modules.rag.domain.legal.document_parser import process_document
from App.modules.rag.domain.legal.passages import passage_key
from tests.support import clause, indexed


class EvidenceTests(unittest.TestCase):
    def test_circular_expansion_is_bounded_and_unnumbered_is_unresolved(self):
        doc = indexed()
        documents.link_references([doc])
        parent = clause(doc, "12.1.1")
        target = clause(doc, "15-3.1")
        unresolved = clause(doc, "15-3.2")["legal_references"][0]
        self.assertEqual(unresolved["resolution_status"], "unresolved")
        package = assemble_evidence("Ödəniş üçün sənəd lazımdır?", [parent, parent], [doc])
        self.assertEqual(package.hits[:2], [parent, target])
        self.assertEqual(len({item["passage_id"] for item in package.items}), len(package.items))
        self.assertEqual(package.relationships[0]["referenced_article_id"], "15-3.1")
        self.assertEqual(package.items[1]["retrieval_source"], "cross_reference")

    def test_document_list_recovers_siblings_and_reports_citation_gaps_by_part(self):
        source = process_document("Maddə 9. Tələb\n9.1. Aşağıdakı sənədlər tələb olunur:\n"
                                  "9.1.1. Ərizə.\n9.1.2. Müqavilənin surəti.", "example.txt")
        child = next(hit for hit in source["chunks"] if hit["metadata"].get("clause") == "9.1.1")
        question = "İcbari sığorta tələbi üçün hansı sənədlər tələb olunur?"
        package = assemble_evidence(question, [child], [source], associations={passage_key(child): {"Q1"}},
                                    part_questions={"Q1": question}, part_ids={"Q1"}, critical_groups=True)
        ids = package.required_part_passages["Q1"]
        self.assertEqual(len(ids), 3)
        self.assertFalse(package.missing_parts)
        evidence = {"S1": {"passage_id": child["metadata"]["chunk_id"]}}
        claim = Claim(text="Ərizə tələb olunur.", source_ids=["S1"], part="Q1")
        self.assertEqual(uncovered_group_parts(package.required_part_passages, [claim], evidence), {"Q1"})

    def test_exclusion_group_adds_matching_condition_only(self):
        source = process_document("Maddə 20. İmtina\n20.0. Sığortaçı aşağıdakı hallarda imtina edir:\n"
                                  "20.0.1. Hadisə qəsdən törədildikdə.\n20.0.2. Sənəd təqdim edilmədikdə.", "example.txt")
        root = next(hit for hit in source["chunks"] if hit["metadata"].get("clause") == "20.0")
        question = "Qəsdən törədilən hadisədə hansı halda ödənişdən imtina edilir?"
        package = assemble_evidence(question, [root], [source], associations={passage_key(root): {"Q1"}},
                                    part_questions={"Q1": question}, critical_groups=True)
        self.assertEqual({item["clause"] for item in package.items if item["passage_id"] in
                          package.required_part_passages["Q1"]}, {"20.0", "20.0.1"})
