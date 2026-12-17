import unittest

from App.modules.rag.domain.legal.provisions import provision_candidates
from App.modules.rag.domain.query.planning import decompose_provisions


class ProvisionTests(unittest.TestCase):
    def test_named_definition_excludes_code_mentions_and_respects_eligibility(self):
        law = {"law_name": "Azərbaycan Respublikasının Mülki Məcəlləsi", "clause": "883.1"}
        entries = [{"text": "935.4. Bu Məcəllədə sığorta müqaviləsi qeyd olunur.", "metadata": law},
                   {"text": "883.1. Sığorta müqaviləsi tərəflərin razılaşmasıdır və ayrıca razılaşmadır.", "metadata": law}]
        query = "Mülki Məcəllədə sığorta müqaviləsi nədir?"
        self.assertEqual(provision_candidates(query, entries, [0, 1]), [1])
        self.assertEqual(provision_candidates(query, entries, [0]), [])
        self.assertEqual(provision_candidates(query, [*entries, entries[1]], [0, 1, 2]), [])

    def test_compound_tariff_preserves_base_amount_as_separate_request(self):
        query = "Avtomobil sahiblərinin icbari sığorta haqqı məbləğinin hesablanması qaydası və baza haqqı"
        formula, base = decompose_provisions(query)
        self.assertIn("hesablanması", formula)
        self.assertIn("baza sığorta haqqı", base)
        records = [{"text": "2.2. Baza sığorta haqqı 50,0 manat məbləğində müəyyən olunur.", "metadata": {
            "legal_document_type": "regulation", "law_name": "Avtonəqliyyat üzrə icbari sığorta haqqı qaydası", "clause": "2.2"}}]
        self.assertEqual(provision_candidates(base, records, [0]), [0])

    def test_auditor_nonpayment_targets_condition_under_named_insurance_law(self):
        query = "Auditor sığortasında hansı halda sığorta haqqı ödənilmədikdə ödənişdən imtina mümkündür?"
        text = "11.1.1. sığortalı sığorta haqqını ödəmədikdə;"
        candidates = [{"text": text, "metadata": {"clause": "11.1.1", "law_name": title}}
                      for title in ("İcbari sığortalar haqqında", "Auditorun peşə məsuliyyətinin icbari sığortası haqqında")]
        self.assertEqual(provision_candidates(query, candidates, [0, 1]), [1])
