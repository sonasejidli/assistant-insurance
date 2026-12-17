import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from App.modules.rag.domain.legal import passages
from App.modules.rag.domain.query import planning, resolution
from App.modules.rag.infrastructure.llm import openrouter
from evaluation.application import query_planner, terminology


MULTI = ("İş qəzası zamanı sığorta ödənişi necə hesablanır, hansı sənədlər tələb olunur "
         "və hansı hallarda ödənişdən imtina edilə bilər?")


def make_plan(text, history=()):
    return query_planner.plan_query(resolution.resolve_query(text, list(history), terminology), "az")


def hit(identifier):
    return {"doc": "source.pdf", "text": f"Evidence {identifier}", "metadata": {"chunk_id": identifier}}


class QueryPlannerTests(unittest.TestCase):
    def test_merge_deduplicates_and_keeps_subquestion_attribution(self):
        shared = hit("shared")
        retriever = Mock(spec=["search"])
        retriever.search.side_effect = [([hit(str(i)), shared], 0.8) for i in range(3)]
        hits, _, associations, parts = query_planner.retrieve_plan(retriever, make_plan(MULTI), k=5, filters={},
                                                               decompose_parts=True, routing=False)
        self.assertEqual(len(hits), 4)
        self.assertEqual(associations[passages.passage_key(shared)], {"Q1", "Q2", "Q3"})
        self.assertEqual([call.args[0].standalone for call in retriever.search.call_args_list], [part.question for part in parts])

    def test_route_keeps_broad_candidate_and_respects_explicit_filter(self):
        broad = hit("broad")
        routed = hit("routed")
        retriever = Mock(spec=["search"])
        retriever.search.side_effect = [([broad], 0.8), ([routed], 0.7)]
        plan = make_plan("İş qəzası zamanı sığorta ödənişi necə hesablanır?")
        hits, _, _, _ = query_planner.retrieve_plan(retriever, plan, k=2, filters={"law": "rule"}, routing=True)
        self.assertEqual(hits, [broad, routed])
        self.assertEqual(retriever.search.call_args_list[0].kwargs["filters"], {"law": "rule"})
        self.assertEqual(retriever.search.call_args_list[1].kwargs["filters"], {"law": "rule", "insurance_type": "occupational"})
        self.assertGreater(planning.route_query(plan.resolution.standalone).confidence, 0.8)

    def test_generated_variants_are_bounded_and_do_not_change_topics_or_numbers(self):
        question = "Sığorta ödənişi 5 günə verilir?"
        response = SimpleNamespace(text='{"alternatives":["SIĞORTA ÖDƏNİŞİ 5 GÜNƏ VERİLİR?", '
                                        '"Sığorta ödənişi 6 günə verilir?", "Sığorta ödənişi üçün 5 günlük müddət"], '
                                        '"hypothetical":"KASKO ödəniş müddəti 5 gün"}')
        with patch.object(openrouter, "API_KEY", "test"), patch.object(openrouter, "ChatOpenRouter") as model:
            model.return_value.invoke.return_value = response
            self.assertEqual(query_planner.generated_queries(question, alternatives=True, hyde=True),
                             planning.GeneratedQueries(("Sığorta ödənişi üçün 5 günlük müddət",)))
            model.return_value.invoke.assert_called_once()

    def test_hypothesis_only_changes_dense_input_and_never_becomes_evidence(self):
        retriever = Mock(spec=["search"])
        source = hit("actual")
        retriever.search.return_value = ([source], 0.8)
        question = "Sığorta ödənişi nə vaxt edilir?"
        hypothesis = "Sığorta ödənişinin müddətini göstərən hüquqi bənd."
        with patch.object(query_planner, "generated_queries", return_value=planning.GeneratedQueries(hypothesis=hypothesis)):
            hits, _, _, _ = query_planner.retrieve_plan(retriever, make_plan(question), k=2, filters={}, hyde=True)
        self.assertEqual(hits, [source])
        original, expanded = [call.args[0] for call in retriever.search.call_args_list]
        self.assertEqual(original.dense_query, question)
        self.assertEqual(expanded.dense_query, hypothesis)
        self.assertEqual(expanded.bm25_query, question)
        self.assertEqual(expanded.rerank_query, question)
