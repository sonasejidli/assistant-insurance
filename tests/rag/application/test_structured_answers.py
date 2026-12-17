import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

from App.modules.rag.application.services import structured_answers
from App.modules.rag.application.services.evidence import assemble_evidence
from App.modules.rag.domain.answers import claims
from App.modules.rag.domain.legal import evidence
from App.modules.rag.infrastructure.llm import openrouter
from evaluation.application import legal_answers
from tests.support import clause, indexed, SOURCE


class StructuredAnswerTests(unittest.TestCase):
    def test_conflicting_versions_kept_but_nonoverlapping_periods_are_distinct(self):
        newer = indexed(SOURCE.replace("5 günə", "7 günə"), "law@2025.txt")
        older = indexed()
        hits = [clause(doc, "12.1.1") for doc in (older, newer)]
        package = assemble_evidence("Ödəniş?", hits, [older, newer], expand=False)
        self.assertEqual(len(package.items), 2)
        self.assertEqual(len(package.conflicts), 1)
        self.assertTrue(evidence.disjoint_periods({"valid_until": "2023-12-31"}, {"effective_date": "2024-01-01"}))
        _, response = legal_answers.generate_legal_answer("Ödəniş?", package, "az")
        self.assertEqual((response.evidence_status, len(response.references)), ("conflicting", 2))

    def test_structured_checks_citations_numbers_negatives_and_judge(self):
        doc = indexed()
        selected = clause(doc, "12.1.1")
        package = assemble_evidence("Ödəniş?", [selected], [doc], expand=False)
        available = {"S1": package.items[0]}
        for text, source in (("Ödəniş 9 günə edilir.", "S1"), ("Qanunda belə öhdəlik yoxdur.", "S1"),
                             ("Ödəniş 5 günə edilir.", "S100")):
            self.assertFalse(claims.claim_is_bound(structured_answers.Claim(text=text, source_ids=[source]), available, set()))
        draft = json.dumps({"evidence_status": "sufficient", "claims": [{"text": "Şərt ödənərsə, ödəniş 5 günə edilir.",
                                                                           "source_ids": ["S1"]}]})
        with patch.object(openrouter, "API_KEY", "test"), patch.object(legal_answers, "invoke", side_effect=[draft, '{"supported":[true]}']):
            legacy, response = legal_answers.generate_legal_answer("Ödəniş?", package, "az", judge=True)
        self.assertIn("[S1]", legacy)
        self.assertEqual(response.evidence_status, "partial")
        self.assertEqual(response.references[0].article, "12")
        self.assertEqual(response.references[0].paragraph, "12.1")
        self.assertEqual(response.references[0].passage_id, selected["metadata"]["chunk_id"])
        with patch.object(openrouter, "API_KEY", "test"), patch.object(legal_answers, "invoke", side_effect=[draft, '{"supported":[false]}']):
            _, response = legal_answers.generate_legal_answer("Ödəniş?", package, "az", judge=True)
        self.assertEqual((response.evidence_status, response.references), ("insufficient", []))
        with patch.object(openrouter, "API_KEY", "test"), patch.object(
            legal_answers, "invoke", side_effect=[draft, TimeoutError("judge unavailable")],
        ):
            _, response = legal_answers.generate_legal_answer("Ödəniş?", package, "az", judge=True)
        self.assertEqual((response.evidence_status, response.references), ("insufficient", []))

    def test_draft_schema_and_wrapper_preserve_unicode_and_ids(self):
        body = {"evidence_status": "partial", "claims": [{"text": "Sığorta ödənişi", "source_ids": ["S1"]}]}
        with patch.dict("os.environ", {"LEGAL_VERIFIED_RELEASE": "1"}):
            for ascii_only in (True, False):
                raw = json.dumps(body, ensure_ascii=ascii_only)
                for output in (raw, "```json\n" + raw + "\n```"):
                    claim = legal_answers.validate_provider_json(structured_answers.Draft, output).claims[0]
                    self.assertEqual((claim.text, claim.source_ids, claim.part), ("Sığorta ödənişi", ["S1"], None))
            self.assertIsNone(legal_answers.validate_provider_json(
                structured_answers.Draft, json.dumps({**body, "clarification": None})).clarification)
            for bad in ("", "{", json.dumps({**body, "extra": True}), json.dumps({
                **body, "claims": [{**body["claims"][0], "id": "duplicate"}] * 2
            })):
                with self.subTest(bad=bad), self.assertRaises(ValidationError):
                    legal_answers.validate_provider_json(structured_answers.Draft, bad)
            bad_source = structured_answers.Claim.model_validate({**body["claims"][0], "source_ids": [""]})
            self.assertFalse(claims.claim_is_bound(bad_source, {}, set()))

    def test_only_complete_fenced_json_reaches_the_same_schema(self):
        fenced = '```json\n{"supported":[true]}\n```'
        with patch.dict("os.environ", {"LEGAL_VERIFIED_RELEASE": "1"}):
            self.assertEqual(legal_answers.validate_provider_json(structured_answers.JudgeResult, fenced).supported, [True])
            for invalid in (fenced[:-3], "commentary\n" + fenced, fenced.replace("true", '"true"')):
                with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                    legal_answers.validate_provider_json(structured_answers.JudgeResult, invalid)
        with patch.dict("os.environ", {"LEGAL_VERIFIED_RELEASE": "0"}), self.assertRaises(ValidationError):
            legal_answers.validate_provider_json(structured_answers.JudgeResult, fenced)

    def test_valid_json_with_length_finish_cannot_be_returned(self):
        response = SimpleNamespace(text='{"claims":[]}', response_metadata={"finish_reason": "length"})
        with (patch.object(openrouter, "ChatOpenRouter"),
              patch.object(openrouter, "OpenRouter"),
              patch.object(openrouter, "invoke_provider", return_value=response)):
            with self.assertRaises(structured_answers.TruncatedProviderOutput):
                legal_answers.invoke("prompt", "data", tokens=64)
