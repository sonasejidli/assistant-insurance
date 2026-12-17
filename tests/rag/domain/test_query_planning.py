import unittest

from App.modules.rag.domain.query import planning, resolution
from evaluation.application import query_planner, terminology


MULTI = ("İş qəzası zamanı sığorta ödənişi necə hesablanır, hansı sənədlər tələb olunur "
         "və hansı hallarda ödənişdən imtina edilə bilər?")


def make_plan(text, history=()):
    return query_planner.plan_query(resolution.resolve_query(text, list(history), terminology), "az")


class QueryPlanningTests(unittest.TestCase):
    def test_intent_routes(self):
        cases = {
            "salam": "greeting", "Necəsən?": "general_conversation", "Sığorta ödənişi necə hesablanır?": "insurance_question",
            "Sığorta qanunu nə deyir?": "legal_question", MULTI: "multi_part_question", "Bəs bu halda?": "ambiguous_question",
            "Sabah hava necə olacaq?": "out_of_scope",
        }
        for question, intent in cases.items():
            with self.subTest(question=question):
                self.assertEqual(make_plan(question).intent, intent)

    def test_followups_share_resolution(self):
        previous = "İcbari sığortada gecikmə olduqda ödəniş müddəti hansı hallarda dəyişir?"
        cases = {"Bəs bu halda?": "şərtlər", "Bəs istisnalar necə?": "istisnalar", "Bu müddət nə qədərdir?": "müddət",
                 "Digər hallarda necə olur?": "digər hallarda", "Bes istisnalar nece?": "istisnalar"}
        for text, word in cases.items():
            with self.subTest(text=text):
                plan = make_plan(text, (previous,))
                resolved = plan.resolution
                self.assertEqual(plan.intent, "follow_up_question")
                self.assertIn(word, resolved.standalone)
                self.assertEqual((resolved.bm25_query, resolved.dense_query, resolved.rerank_query), (resolved.standalone,) * 3)
                self.assertEqual(resolved.history, (previous,))
                self.assertEqual(resolved.original, text)
        plan = make_plan("Bəs sağlamlıq məlumatları?", ("Şəxsi məlumatlarım sığorta şirkətində necə qorunur?",))
        self.assertIn("sağlamlıq məlumatları", plan.resolution.normalized)
        switched = make_plan("Bəs təkrarsığorta necə işləyir?", (previous,))
        self.assertEqual(switched.resolution.context, ())
        self.assertNotIn("İcbari", switched.resolution.standalone)

    def test_decomposition_keeps_dependent_request_intact(self):
        plan = make_plan(MULTI)
        self.assertEqual(len(plan.parts), 3)
        self.assertTrue(all(part.question.startswith("İş qəzası") for part in plan.parts))
        coupled = "Ödəniş necə hesablanır və hansı sənədlər tələb olunur, əgər hadisə iş yerində olubsa?"
        self.assertEqual(planning.decompose(coupled), (coupled,))

    def test_short_followups_require_an_insurance_anchor(self):
        prior = "İcbari tibbi sığorta nəyi əhatə edir?"
        question = "İstisnalar hansılardır?"
        plan = make_plan(question, (prior, "Hansı sənədlər lazımdır?"))
        self.assertEqual(plan.intent, "follow_up_question")
        self.assertEqual(plan.resolution.context, (prior,))
        self.assertEqual(make_plan(question).intent, "ambiguous_question")
        self.assertEqual(make_plan(question, (prior, "Sabah hava necə olacaq?")).intent, "ambiguous_question")
        self.assertEqual(make_plan("Sabah hava necə olacaq?", (prior,)).intent, "out_of_scope")

    def test_named_laws_with_shared_predicate_split_without_leaking_scope(self):
        parts = planning.decompose_v2("İcbari sığortada və iş qəzası sığortasında gecikmiş müraciətə hansı müddətlər tətbiq olunur?")
        self.assertEqual(len(parts), 2)
        self.assertIn("gecikmiş müraciətə", parts[0])
        self.assertIn("gecikmiş müraciətə", parts[1])
        self.assertNotIn("iş qəzası", parts[0])
        self.assertNotIn("İcbari", parts[1])

    def test_rewrite_keeps_explicit_conditions_and_original_text(self):
        text = "İş qəzasında əgər müddət keçibsə, ödəniş necə hesablanır və hansı sənədlər tələb olunur?"
        self.assertEqual(planning.decompose_v2(text), (text,))
        query = "İşdə qəza olub, pulu nə vaxt ala bilərəm?"
        self.assertTrue(planning.formal_variant(query).startswith(query))
        self.assertIn("peşə əmək qabiliyyətinin", planning.formal_variant(query))
