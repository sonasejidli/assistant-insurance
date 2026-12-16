import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from App import main
from App.modules.rag.application.services import retrieval
from App.modules.rag.domain.language import lexical
from App.modules.rag.infrastructure.retrieval import text_retriever
from App.modules.rag.module import ask_use_case, document_routes, question_routes
from App.modules.rag.presentation import schemas
from tests.support import RetrieverCase


class SearchRouteWithRetrieverTests(RetrieverCase):
    def test_azerbaijani_followups_share_one_standalone_query_across_retrieval(self):
        cases = (
            ("Bəs bu halda?", "İcbari sığortada sığorta ödənişi hansı hallarda həyata keçirilir?",
             "İcbari sığortada sığorta ödənişi üçün hansı şərtlər tətbiq olunur?"),
            ("Bəs istisnalar necə?", "İcbari sığortada sığorta ödənişi necə hesablanır?",
             "İcbari sığortada sığorta ödənişi ilə bağlı hansı istisnalar var?"),
            ("Bu müddət neçə ildir?", "Tibbi sığorta müqaviləsinin qüvvədə olma müddəti nə qədərdir?",
             "Tibbi sığorta müqaviləsinin qüvvədə olma müddəti neçə ildir?"),
            ("Bu qayda KASKO-ya da aiddir?", "İcbari avtomobil sığortasında sığorta ödənişi necə hesablanır?",
             "İcbari avtomobil sığortasında sığorta ödənişi ilə bağlı qayda KASKO-ya da aiddir?"),
        )
        with patch.object(main.app.state, "retriever", self.retriever, create=True):
            client = TestClient(main.app)
            for question, prior, standalone in cases:
                for endpoint in ("/ask", "/search"):
                    with (
                        self.subTest(question=question, endpoint=endpoint),
                        patch.object(retrieval, "lexical_query", wraps=lexical.lexical_query) as lexical_query,
                        patch.object(text_retriever, "rerank_documents", side_effect=lambda q, docs: docs) as rerank,
                        patch.object(ask_use_case, "answer_question", return_value="Cavab [S1].") as generate,
                    ):
                        response = client.post(endpoint, json={
                            "question": question, "language": "az",
                            "history": ["Sosial sığorta nədir?", prior, "Salam"],
                        })
                        self.assertEqual(response.status_code, 200)
                        lexical_query.assert_called_once_with(standalone)
                        self.embed.assert_called_with([standalone], kind="query")
                        self.assertEqual(rerank.call_args.args[0], standalone)
                        if endpoint == "/ask":
                            self.assertEqual(generate.call_args.args[0], question)
                            self.assertEqual(generate.call_args.kwargs["history"], [prior])

    def test_lookup_and_search_endpoints(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=self.retriever)))
        result = question_routes.search_documents(question_routes.SearchRequest(question="Article 20.0.2", filters=schemas.SearchFilters(law="999-IIIQ")), request)
        self.assertEqual(result["match_type"], "article")
        self.assertIsNone(result["score"])
        self.assertEqual(result["hits"], [self.chunks[0]])
        self.assertEqual(document_routes.get_article("20.0.2", request, law="999-IIIQ")["hits"], [self.chunks[0]])
        with self.assertRaises(HTTPException) as error:
            document_routes.get_article("bad", request)
        self.assertEqual(error.exception.status_code, 422)

    def test_http_search_and_article_routes(self):
        with patch.object(main.app.state, "retriever", self.retriever, create=True):
            client = TestClient(main.app)
            response = client.post("/search", json={"question": "Article 20.0.2", "filters": {"law": "999-IIIQ"}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["hits"], [self.chunks[0]])
            self.assertEqual(client.get("/articles/99.1").status_code, 404)
            self.assertEqual(client.get("/articles/bad").status_code, 422)
            self.assertEqual(client.post("/search", json={"question": "insurance", "filters": {"topic": "unknown"}}).status_code, 422)


class SearchRouteTests(unittest.TestCase):
    def test_unresolved_followups_ask_for_clarification_without_searching(self):
        search = Mock()
        with patch.object(main.app.state, "retriever", SimpleNamespace(search=search), create=True):
            client = TestClient(main.app)
            for endpoint in ("/ask", "/search"):
                for history in ([], ["İcbari sığortada avtomobil yanıb və ya oğurlanıbsa ödəniş edilirmi?"],
                                ["İcbari sığortada ödəniş hansı hallarda verilir?", "Bu gün hava necədir?"]):
                    response = client.post(endpoint, json={"question": "Bəs bu halda?", "history": history})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["intent"], "clarification")
                    self.assertIn("halı", response.json()["answer"])
            search.assert_not_called()
