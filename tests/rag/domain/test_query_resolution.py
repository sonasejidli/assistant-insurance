import unittest

from App.modules.rag.domain.query import resolution
from tests.support import RetrieverCase, TERMINOLOGY


class QueryResolutionWithRetrieverTests(RetrieverCase):
    def test_article_in_history_does_not_switch_followup_to_exact_lookup(self):
        query = resolution.resolve_query("Bəs ödəniş nə vaxt edilir?", ["Maddə 20.0.2 nə deyir?"], TERMINOLOGY)
        self.assertIsNotNone(query.standalone)
        state = self.retriever._preprocess({
            "question": query.standalone,
            "original_question": query.original,
        })
        self.assertEqual(state["articles"], [])
        self.assertTrue(state["query_tokens"])


class QueryResolutionTests(unittest.TestCase):
    def test_follow_up_rewrites_only_context_dependent_questions(self):
        previous = ["What is the medical insurance claim deadline?"]
        self.assertEqual(resolution.resolve_query("What about exclusions?", previous, TERMINOLOGY).context, tuple(previous))
        self.assertEqual(resolution.resolve_query("What is motor insurance?", previous, TERMINOLOGY).context, ())
        self.assertIsNone(resolution.resolve_query("What about exclusions?", [], TERMINOLOGY).standalone)
