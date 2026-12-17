"""Questions of other modules, which have no conversation around them."""

import unittest
from unittest.mock import Mock

from App.modules.rag.application.options import AnswerOptions
from App.modules.rag.application.services.query_planning import QueryPlanner
from App.modules.rag.application.tracing import RequestTracer
from App.modules.rag.application.use_cases.search_documents import SearchCommand, SearchDocuments
from tests.support import TEMPLATES, TERMINOLOGY


FOLLOW_UP = "Hansı sənədlər tələb olunur?"


class StandaloneSearchTests(unittest.TestCase):
    def search(self, **changes):
        options, self.retriever = AnswerOptions(), Mock()
        self.retriever.search.return_value = [{"doc": "law.pdf", "text": "Maddə"}], 1.0
        use_case = SearchDocuments(QueryPlanner(Mock(), options, TERMINOLOGY), RequestTracer(options, Mock(), Mock()),
                                   lambda: self.retriever, TEMPLATES)
        return use_case(SearchCommand(FOLLOW_UP, 5, **changes))

    def test_a_question_that_looks_like_a_follow_up_is_searched(self):
        self.assertEqual(len(self.search(standalone=True)["hits"]), 1)
        self.assertEqual(self.retriever.search.call_args.args, (FOLLOW_UP,))

    def test_a_chat_is_still_asked_for_the_topic(self):
        self.assertEqual(self.search()["match_type"], "clarification")
        self.retriever.search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
