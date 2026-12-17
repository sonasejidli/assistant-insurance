import json
import unittest

from App.modules.rag.domain.language import lexical
from App.modules.rag.domain.language.azerbaijani import LEMMATIZER, normalize_az
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.domain.query import intent
from tests.support import TERMINOLOGY


class LexicalTests(unittest.TestCase):
    def test_expands_roles_without_conflating_them(self):
        for term, expected, unrelated in (
            ("policyholder", "sığortalı", "sığortaçı"),
            ("insurer", "sığortaçı", "faydalanan şəxs"),
            ("insured person", "sığorta olunan", "sığortalı"),
            ("beneficiary", "faydalanan şəxs", "sığortaçı"),
        ):
            expanded = lexical.expand_query(term, TERMINOLOGY)
            self.assertIn(expected, expanded)
            self.assertNotIn(unrelated, expanded)

    def test_colloquial_azerbaijani_queries_connect_to_formal_concepts(self):
        cases = (
            ("Maşınla başqasının malına ziyan vursam, ən çox nə qədər qarşılanır?",
             "üçüncü şəxslərin əmlakına dəyən zərər üzrə 5000 manat", "third_party_property_damage"),
            ("Masinla basqasinin malina ziyan vursam, en cox ne qeder qarsilanir?",
             "üçüncü şəxslərin əmlakına dəyən zərər üzrə 5000 manat", "third_party_property_damage"),
            ("Sığortaçıya qəzanı nə vaxt xəbər eləməliyəm?",
             "Sığorta hadisəsi barədə məlumat vermək", "event_notice"),
            ("Həkimə getməyin xərcini kim qarşılayır?",
             "Tibbi xidmətlərin dəyəri", "medical_services"),
        )
        for question, passage, concept in cases:
            with self.subTest(question=question):
                token = lexical.concept_token(concept)
                self.assertIn(token, lexical.lexical_query(question, TERMINOLOGY)[0])
                self.assertIn(token, lexical.lexical_tokens(passage, TERMINOLOGY.direct_concepts(passage)))
                self.assertEqual(intent.classify_intent_rule(question, TERMINOLOGY), "insurance_question")

    def test_contextual_terminology_keeps_legal_concepts_distinct(self):
        cases = {
            "Sığorta pulu nə qədərdir?": set(),
            "Sığorta pulunu nə qədər ödəməliyəm?": {"premium"},
            "Sığorta pulunu nə vaxt alacağam?": {"payout"},
            "Sığorta pulunu əvvəl ödəyəcəyəm, sonra nə vaxt alacağam?": set(),
            "Ödəyəcəyim pul sığorta üçün nə qədərdir?": {"premium"},
            "Zərərimin ödənilməsi üçün sığortaya müraciət etməliyəm?": {"payout"},
            "Ödəniş limiti nədir?": set(),
            "Ödəniş limiti əmlakın dəyərinə bağlıdır?": {"sum_insured"},
            "Üçüncü şəxs üçün ödəniş limiti nədir?": {"liability_limit"},
            "Maşının sığortası": {"motor_insurance"},
            "Maaş və əmək müqaviləsi": {"wages"},
            "Maaş və digər gəlirlər": {"income"},
            "Maaş": set(),
            "Daşınmaz əmlakın sığortası": {"real_estate"},
        }
        for question, expected in cases.items():
            with self.subTest(question=question):
                self.assertEqual(TERMINOLOGY.query_concepts(question), expected)
        self.assertEqual(TERMINOLOGY.direct_concepts("Sığorta pulunu nə vaxt alacağam?"), set())

    def test_salary_calculation_expansion_preserves_conditions_and_amounts(self):
        question = "2026-cı ildə maaşım 8 500,50 manatdırsa, haqq hesablanmasında həddin təsiri nədir?"
        expanded = lexical.expand_query(question, TERMINOLOGY)
        self.assertTrue(expanded.startswith(question + " "))
        for term in ("əməkhaqqı", "sığorta haqqı", "hesablanma qaydası", "tarif", "hədd", "sığorta məbləği"):
            self.assertIn(term, expanded)
        self.assertNotIn("tibbi sığorta", expanded)
        self.assertNotIn("sığorta ödənişi", expanded)
        self.assertEqual(intent.classify_intent_rule(question, TERMINOLOGY), "insurance_question")

    def test_terminology_can_load_a_new_concept_from_configuration(self):
        configuration = json.loads("""{
          "concepts": {"renewal": {"aliases": ["müqavilənin yenilənməsi"]}},
          "expressions": [{"phrases": ["müqaviləni uzatmaq"], "candidates": {"renewal": []}}]
        }""")
        dictionary = InsuranceTerminology(configuration)
        self.assertEqual(dictionary.query_concepts("Müqaviləni uzatmaq"), {"renewal"})
        self.assertEqual(dictionary.direct_concepts("Müqaviləni uzatmaq"), set())
        self.assertEqual(dictionary.direct_concepts("Müqavilənin yenilənməsi"), {"renewal"})

    def test_azerbaijani_nominal_lemmas_preserve_case_distinctions_and_unknown_words(self):
        self.assertEqual(normalize_az("Ə I İ Ö Ü Ğ Ş Ç I\u0307"), "ə ı i ö ü ğ ş ç i")
        for word, expected in {
            "hesablanmasında": "hesablanma", "hesablanması": "hesablanma",
            "SIĞORTANIN": "sığorta", "ödənişlərdən": "ödəniş", "həddin": "hədd",
            "tariflərə": "tarif", "sığortalarımızdan": "sığorta", "öhdəliyimizə": "öhdəlik",
            "sığortalının": "sığortalı", "sığortaçının": "sığortaçı",
            "qaranlıqdan": "qaranlıqdan", "kitaplardan": "kitaplardan",
        }.items():
            with self.subTest(word=word):
                self.assertEqual(LEMMATIZER.lemmatize(word), expected)
