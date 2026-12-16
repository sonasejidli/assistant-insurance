import json
import unittest
from copy import deepcopy
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from App import main
from App.modules.rag.application.services import free_text_answers
from App.modules.rag.application.tracing import retrieval_trace
from App.modules.rag.domain.answers import citations, salary, templates
from App.modules.rag.domain.query import resolution
from App.modules.rag.infrastructure.llm import openrouter
from App.modules.rag.infrastructure.retrieval import text_retriever
from App.modules.rag.module import ask_use_case, legal_answers, options, query_planner, question_routes, text_answers
from App.modules.rag.presentation import schemas
from tests.support import clause, indexed, RetrieverCase, UNINDEXED_REQUEST


MULTI = ("İş qəzası zamanı sığorta ödənişi necə hesablanır, hansı sənədlər tələb olunur "
         "və hansı hallarda ödənişdən imtina edilə bilər?")


def make_plan(text, history=()):
    return query_planner.plan_query(resolution.resolve_query(text, list(history)), "az")


def hit(identifier):
    return {"doc": "source.pdf", "text": f"Evidence {identifier}", "metadata": {"chunk_id": identifier}}


class AskRouteWithRetrieverTests(RetrieverCase):
    def test_ask_passes_lexical_evidence_to_generation_below_cosine_threshold(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=self.retriever)))
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs), patch.object(
            ask_use_case, "answer_question", return_value="Cavab [S1]"
        ) as generate:
            response = question_routes.ask(schemas.Question(question="sığorta ödənişinin vaxtı",
                                              filters=schemas.SearchFilters(insurance_type="medical")), request)
        self.assertEqual(response["sources"][0]["doc"], "medical.pdf")
        self.assertEqual(generate.call_args.args[1][0], self.chunks[0])


class AskRouteTests(unittest.TestCase):
    def test_low_cosine_evidence_reaches_citation_checked_generation(self):
        hits = [{"doc": "law.txt", "text": "Relevant evidence"}]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            retriever=SimpleNamespace(search=lambda question: (hits, 0.1))
        )))
        with patch.object(ask_use_case, "answer_question", return_value="Answer [S1].") as generate:
            result = question_routes.ask(schemas.Question(question="What is insurance?", language="en"), request)
        generate.assert_called_once()
        self.assertEqual(result["sources"][0]["doc"], "law.txt")

    def test_answer_failure_returns_localized_status_without_a_legal_conclusion(self):
        import httpx
        from App.modules.rag.application.capture import recording

        hit = {"doc": "law.txt", "text": "Relevant evidence"}
        retriever = SimpleNamespace(search=lambda question: ([hit], 0.9),
                                    documents=[{"doc": "law.txt", "chunks": [hit]}])
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        request_to_provider = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
        rejected = httpx.Response(429, request=request_to_provider, headers={"x-request-id": "fixture-429"},
                                  json={"error": {"code": 429, "message": "internal provider detail"}})
        cases = [
            (free_text_answers.AnswerFormatError(), "verification_failed", "Cavabı etibarlı şəkildə yoxlamaq mümkün olmadı."),
            (httpx.HTTPStatusError("private", request=request_to_provider, response=rejected), "provider_rate_limit",
             "Cavab xidməti müvəqqəti əlçatan deyil. Bir qədər sonra yenidən cəhd edin."),
            (httpx.ReadTimeout("private"), "provider_timeout",
             "Cavab xidməti vaxtında cavab vermədi. Yenidən cəhd edin."),
            (RuntimeError("private"), "internal_error", "Sorğunu emal etmək mümkün olmadı. Yenidən cəhd edin."),
        ]
        for error, status, message in cases:
            with (self.subTest(error=type(error).__name__),
                  patch.object(ask_use_case, "answer_question", side_effect=error), recording() as trace):
                question = ("İşəgötürən sığorta müqaviləsi bağlamayıbsa, mən hüquqlarımı necə qoruyacağam?"
                            if status == "provider_rate_limit" else "Sığorta nəyi əhatə edir?")
                result = question_routes.ask(schemas.Question(question=question, language="az"), request)
                self.assertEqual(result["delivery_status"], status)
                self.assertEqual(result["delivery_message"], message)
                self.assertEqual(result["answer"], "")
                self.assertIsNone(result["answer_mode"])
                self.assertEqual(result["sources"], [])
                self.assertEqual(result["references"], [])
                self.assertEqual(result["limits"], [])
                self.assertEqual(trace["assembled_evidence"][0]["text"], hit["text"])
                if status == "provider_rate_limit":
                    self.assertEqual(trace["answer_failure"]["http_status"], 429)
                    self.assertEqual(trace["answer_failure"]["stage"], "generation")
                    self.assertEqual(trace["answer_failure"]["provider"], "openrouter")
                    self.assertEqual(trace["answer_failure"]["provider_request_id"], "fixture-429")
                    self.assertNotIn("internal provider detail", str(result))

    def test_api_returns_numbered_sources_for_each_cited_chunk(self):
        hits = [{"text": "one", "doc": "policy.txt"}, {"text": "two", "doc": "policy.txt"}]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            retriever=SimpleNamespace(search=lambda question: (hits, 0.9))
        )))
        with patch.object(ask_use_case, "answer_question", return_value="Answer [S1][S2]"):
            response = question_routes.ask(schemas.Question(question="What is insurance?", language="en"), request)
        self.assertEqual(response, {"answer": "Answer [S1][S2]",
                                    "sources": [{"id": "S1", "document_number": 1, "doc": "policy.txt", "text": "one"},
                                                {"id": "S2", "document_number": 2, "doc": "policy.txt", "text": "two"}], "warnings": [],
                                    "disclaimer": templates.get_disclaimer_footer("en"), "limits": [],
                                    "previews": [], "related_articles": []})

    def test_empty_hits_do_not_call_model(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            retriever=SimpleNamespace(search=lambda question: ([{"doc": "law.txt", "text": " "}], 0.9))
        )))
        with patch.object(ask_use_case, "answer_question") as answer_question:
            response = question_routes.ask(schemas.Question(question="What is insurance?", language="en"), request)
        answer_question.assert_not_called()
        self.assertEqual(response, {"answer": templates.limited_answer("en"), "sources": [], "warnings": [],
                                    "answer_mode": "NOT_FOUND", "evidence_status": "insufficient",
                                    "disclaimer": templates.get_disclaimer_footer("en"), "limits": [],
                                    "previews": [], "related_articles": []})
        with patch.object(openrouter, "ChatOpenRouter") as model:
            self.assertEqual(text_answers.answer_question("Question?", []), citations.NOT_FOUND)
        model.assert_not_called()

    def test_api_rejects_whitespace_question(self):
        with self.assertRaises(HTTPException):
            question_routes.ask(schemas.Question(question="   "), UNINDEXED_REQUEST)

    def test_intent_small_talk_skips_retrieval(self):
        cases = [
            ("salam", "greeting", "az"),
            ("hello", "greeting", "en"),
            ("hi", "greeting", "en"),
            ("привет", "greeting", "ru"),
            ("sağ ol", "thanks", "az"),
            ("kimsən?", "bot_info", "az"),
            ("Who are you?", "bot_info", "en"),
            ("Goodbye!", "goodbye", "en"),
        ]
        for message, intent, lang in cases:
            with self.subTest(message=message):
                retriever = SimpleNamespace(search=Mock(side_effect=AssertionError('retrieval should not be called')))
                request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
                with patch.object(ask_use_case, "answer_question") as generate, patch.object(query_planner, "classify_intent") as classify:
                    response = question_routes.ask(schemas.Question(question=message, filters={}), request)
                retriever.search.assert_not_called()
                generate.assert_not_called()
                classify.assert_not_called()
                self.assertEqual(response.get('intent'), intent)
                self.assertEqual(response.get('sources'), [])
                self.assertEqual(response["quick_replies"], [])
                self.assertEqual(response["language"], lang)
                if intent == "greeting":
                    opening = templates.get_opening(lang)
                    self.assertEqual(response["answer"], opening["greeting"])
                    self.assertEqual(response["follow_up_messages"], [opening["follow_up"]])
                else:
                    self.assertEqual(response["answer"], templates.get_intent_template(lang, intent))

    def test_azerbaijani_greeting_uses_requested_wording(self):
        response = question_routes.ask(schemas.Question(question="salam"), UNINDEXED_REQUEST)
        self.assertEqual(response["answer"],
                         "Xoş gəlmisiniz. Mən Azərbaycan sığorta qanunvericiliyi üzrə intellektual axtarış "
                         "köməkçisiyəm. Cavablarımı konkret qanun, maddə və bəndə istinadla təqdim edirəm.")
        self.assertEqual(response["follow_up_messages"], ["Sizə necə kömək edə bilərəm?"])

    def test_out_of_scope_skips_retrieval_and_suggests_examples(self):
        message = "what's the weather"
        retriever = SimpleNamespace(search=Mock(side_effect=AssertionError('retrieval should not be called')))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        response = question_routes.ask(schemas.Question(question=message), request)
        self.assertEqual(response.get('intent'), 'out_of_scope')
        self.assertEqual(response.get('sources'), [])
        self.assertEqual(response.get('answer'), templates.get_intent_template('en', 'out_of_scope'))
        self.assertEqual(response.get('quick_replies'), templates.get_examples('en')[:2])

    def test_insurance_question_calls_retrieval_and_returns_citations(self):
        hits = [{
            'doc': 'law.txt',
            'text': 'Indexed passage evidence.',
            'metadata': {'law_name': 'Insurance law', 'article': '1', 'clause': '1.1'},
        }]
        retriever = SimpleNamespace(
            search=Mock(return_value=(hits, 1.0)),
            documents=[{'doc': 'law.txt', 'metadata': {}, 'chunks': hits}],
        )
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        questions = (
            'Salam, sığorta ödənişi necə hesablanır?',
            'İstehsalatda bədbəxt hadisə kimi hansı hallar qəbul olunur?',
        )
        for question in questions:
            with self.subTest(question=question):
                retriever.search.reset_mock()
                with patch.object(ask_use_case, 'answer_question', return_value='Cavab [S1].') as generate:
                    response = question_routes.ask(schemas.Question(question=question), request)
                retriever.search.assert_called_once()
                self.assertEqual(generate.call_args.kwargs['language'], 'az')
                self.assertIn('[S1]', response['answer'])
                self.assertTrue(response['sources'])
        self.assertEqual(response['sources'][0]['id'], 'S1')
        self.assertEqual(response['sources'][0].get('law_name'), 'Insurance law')

    def test_ambiguous_standalone_question_asks_for_clarification(self):
        retriever = SimpleNamespace(search=Mock())
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        response = question_routes.ask(schemas.Question(question="What is it?"), request)
        self.assertIn("clarify", response["answer"].lower())
        self.assertEqual(response["sources"], [])
        retriever.search.assert_not_called()

    def test_standalone_question_does_not_retrieve_with_unrelated_history(self):
        retriever = SimpleNamespace(search=Mock(return_value=([], 0.0)))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        question_routes.ask(schemas.Question(question="What is motor insurance?", history=["What is a medical claim?"]), request)
        retriever.search.assert_called_once_with("What is motor insurance?")

    def test_follow_up_is_rewritten_for_retrieval_but_not_for_generation(self):
        retriever = SimpleNamespace(search=Mock(return_value=([{"doc": "law.txt", "text": "Evidence"}], 0.9)))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        question = schemas.Question(question="What about exclusions?",
                                 history=["What is motor insurance?", "How does medical insurance work?", "Thanks"])
        with patch.object(ask_use_case, "answer_question", return_value="Answer [S1]") as generate, self.assertLogs(
            "App.modules.rag.application", "DEBUG",
        ) as logs:
            question_routes.ask(question, request)
        retriever.search.assert_called_once_with(resolution.QueryResolution(
            "What about exclusions?", "What exclusions apply to medical insurance?",
            ("How does medical insurance work?",),
        ))
        self.assertEqual(generate.call_args.args[0], "What about exclusions?")
        self.assertEqual(generate.call_args.kwargs["history"], ["How does medical insurance work?"])
        event = next(record for record in logs.records if getattr(record, "event", None) == "query_resolution")
        self.assertEqual(event.original_chars, len(question.question))
        self.assertEqual(event.resolved_chars, len("What exclusions apply to medical insurance?"))
        self.assertEqual(event.context_turns, 1)
        self.assertNotIn(question.question, " ".join(logs.output))

    def test_ambiguous_query_returns_targeted_clarification_without_claims(self):
        hits = [{"doc": "law.pdf", "text": "Evidence"}]
        retriever = SimpleNamespace(search=Mock(return_value=(hits, 0.9)))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        model = Mock()
        model.invoke.return_value = SimpleNamespace(text="CLARIFY\nDo you mean the premium or the payout?")
        with patch.object(openrouter, "API_KEY", "key"), patch.object(openrouter, "ChatOpenRouter", return_value=model):
            result = question_routes.ask(schemas.Question(question="What is the insurance amount?", language="en"), request)
            model.invoke.return_value = SimpleNamespace(text="CLARIFY\nA claim.\nIs this right?")
            with self.assertRaises(free_text_answers.AnswerFormatError):
                text_answers.answer_question("Question?", hits)
        self.assertEqual(result["answer"], "Do you mean the premium or the payout?")
        self.assertEqual(result["intent"], "clarification")
        self.assertEqual(result["sources"], [])

    def test_partial_answer_keeps_related_points_with_localized_framing(self):
        hits = [
            {"doc": "law.txt", "text": "Evidence", "metadata": {"article": "1", "clause": "1.1"}},
            {"doc": "other.txt", "text": "The details are regulated elsewhere."},
        ]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            retriever=SimpleNamespace(search=Mock(return_value=(hits, 1.0)))
        )))
        points = "- Related details are regulated elsewhere. [S2]\n- The rule applies here. [S1]"
        model = Mock()
        model.invoke.return_value = SimpleNamespace(text=citations.PARTIAL_PREFIX + points)
        with patch.object(openrouter, "API_KEY", "key"), patch.object(openrouter, "ChatOpenRouter", return_value=model):
            result = question_routes.ask(schemas.Question(question="Compare articles 1.1 and 2.1", language="en"), request)
        self.assertEqual(result["answer"], templates.limited_answer("en", points))
        self.assertEqual([source["id"] for source in result["sources"]], ["S1", "S2"])
        self.assertEqual(result["warnings"], [])

    def test_salary_question_calculates_conditional_health_contribution_from_index(self):
        hit = {
            "doc": "medical.pdf",
            "text": "sığortaolunan tərəfindən əməkhaqqının 8000 manatadək olan hissəsindən 2 faiz, "
                    "8000 manatdan yuxarı olan hissəsindən 0,5 faiz;",
            "metadata": {"article": "15-10", "clause": "15-10.1.2"},
        }
        retriever = SimpleNamespace(
            lookup_article=Mock(return_value=[hit]),
            search=Mock(),
            documents=[{"doc": "medical.pdf", "chunks": [hit]}],
        )
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        with patch.object(ask_use_case, "answer_question") as model:
            result = question_routes.ask(schemas.Question(question="mənim maaşım 1000 dır illik nə qədər mənə sığorta düşür"), request)
        model.assert_not_called()
        retriever.search.assert_not_called()
        retriever.lookup_article.assert_called_once_with("15-10.1.2", {"insurance_type": "medical"})
        self.assertIn("aylıq brüt", result["answer"])
        self.assertIn("**20 AZN**", result["answer"])
        self.assertIn("**240 AZN** edir [S1]", result["answer"])
        self.assertIn("Sosial sığortanı", result["answer"])
        self.assertEqual(result["sources"][0]["url"], "/documents/medical.pdf/preview/0")
        self.assertIn("**165 AZN**", salary.salary_health_answer(Decimal("9000"), True, hit["text"]))
        self.assertIsNone(salary.salary_health_answer(Decimal("1000"), True, "No matching rate"))
        self.assertIsNone(salary.salary_insurance_request("İllik maaşım 12000 AZN, sığorta nə qədərdir?"))
        self.assertIsNone(salary.salary_insurance_request("Xalis maaşım 1000 AZN, illik sığorta nə qədərdir?"))

    def test_comparison_requires_both_laws_to_be_cited(self):
        def search(question, filters, article=None):
            law = filters["law"]
            return [{"doc": law + ".txt", "text": "Evidence", "metadata": {"law_name": law}}], 0.9
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=SimpleNamespace(search=search))))
        question = schemas.Question(question="Compare exclusions", language="en", mode="comparison", compare_laws=["Law A", "Law B"])
        with patch.object(ask_use_case, "answer_question", return_value="Only first [S1]"):
            result = question_routes.ask(question, request)
        self.assertEqual(result["answer"], templates.limited_answer("en"))
        self.assertEqual(result["sources"], [])
        with patch.object(ask_use_case, "answer_question", return_value="First [S1], second [S2]"):
            result = question_routes.ask(question, request)
        self.assertEqual([source["doc"] for source in result["sources"]], ["Law A.txt", "Law B.txt"])

    def test_multi_article_answer_requires_citations_for_each_article(self):
        hits = [{"doc": "law.txt", "text": "First", "metadata": {"article": "1", "clause": "1.1"}},
                {"doc": "law.txt", "text": "Second", "metadata": {"article": "2", "clause": "2.1"}}]
        retriever = SimpleNamespace(search=Mock(return_value=(hits, 1.0)))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        question = schemas.Question(question="Compare articles 1.1 and 2.1", language="en")
        with patch.object(ask_use_case, "answer_question", return_value="First [S1]"):
            self.assertEqual(question_routes.ask(question, request)["answer"], templates.limited_answer("en"))
        with patch.object(ask_use_case, "answer_question", return_value="First [S1], second [S2]"):
            self.assertEqual(question_routes.ask(question, request)["answer"], "First [S1], second [S2]")

    def test_comparison_rejects_overlapping_documents(self):
        retriever = SimpleNamespace(search=lambda *args, **kwargs: ([{"doc": "same.txt", "text": "Evidence"}], 0.9))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        question = schemas.Question(question="Compare", mode="comparison", compare_laws=["Law A", "Law B"])
        with self.assertRaises(HTTPException) as error:
            question_routes.ask(question, request)
        self.assertEqual(error.exception.status_code, 422)

    def test_related_articles_and_limits_use_only_cited_hits(self):
        cited = {"doc": "law.txt", "text": "Payment within 10 working days.",
                 "metadata": {"article": "1", "clause": "1.1"},
                 "references": [{"target": "2.1", "target_chunk": 1}]}
        related = {"doc": "law.txt", "text": "Related provision", "metadata": {"article": "2", "clause": "2.1"}}
        unused = {"doc": "law.txt", "text": "Penalty is 90%."}
        document = {"doc": "law.txt", "chunks": [cited, related, unused]}
        retriever = SimpleNamespace(search=lambda *args, **kwargs: ([cited, unused], 0.9), documents=[document])
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        with patch.object(ask_use_case, "answer_question", return_value="Answer [S1]"):
            result = question_routes.ask(schemas.Question(question="What is the deadline?", mode="limits"), request)
        self.assertEqual([row["value"] for row in result["limits"]], ["10 working days"])
        self.assertEqual(result["related_articles"][0]["article"], "2.1")
        self.assertEqual(result["previews"][0]["url"], "/documents/law.txt/preview/0")
        self.assertEqual(result["sources"][0]["url"], "/documents/law.txt/preview/0")

    def test_not_found_is_localized_without_model_call(self):
        retriever = SimpleNamespace(search=Mock())
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        with patch.object(ask_use_case, "answer_question") as model:
            result = question_routes.ask(schemas.Question(question="Вопрос?", language="ru"), request)
        model.assert_not_called()
        retriever.search.assert_not_called()
        self.assertEqual(result.get("intent"), "out_of_scope")
        self.assertEqual(result["answer"], templates.get_intent_template("ru", "out_of_scope"))
        self.assertEqual(result.get("quick_replies"), templates.get_examples("ru")[:2])

    def test_auto_language_localizes_missing_answer(self):
        retriever = SimpleNamespace(search=lambda *args, **kwargs: ([], 0.0))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(retriever=retriever)))
        for text, language in [("Sığorta ödənişi nədir?", "az"),
                               ("Что такое страхование?", "ru"), ("What is insurance?", "en")]:
            with self.subTest(text=text):
                result = question_routes.ask(schemas.Question(question=text), request)
                self.assertEqual(result["answer"], templates.limited_answer(language))
                self.assertEqual(result["disclaimer"], templates.get_disclaimer_footer(language))

    def test_ask_structured_returns_compatible_insufficient_schema(self):
        retriever = SimpleNamespace(search=Mock(return_value=([], 0.0)))
        with patch.object(options, "structured_answers", True), patch.object(main.app.state, "retriever", retriever, create=True):
            response = TestClient(main.app).post("/ask", json={"question": "Sığorta ödənişi necə hesablanır?"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["evidence_status"], "insufficient")
        self.assertEqual(response.json()["sources"], [])

    def test_ask_repairs_invalid_reference_and_keeps_deterministic_source_ids(self):
        doc = indexed()
        hit = clause(doc, "12.1.1")
        metadata = hit["metadata"]

        def search(*args, **kwargs):
            retrieval_trace.set({(metadata["document_id"], metadata["chunk_id"]): [{"bm25_rank": 1}]})
            return [hit], 0.9

        retriever = SimpleNamespace(search=search, documents=[doc])
        draft = {"evidence_status": "sufficient", "claims": [{"text": "Şərt ödənərsə, ödəniş 5 günə edilir.",
                                                             "source_ids": ["S1"]}]}
        invalid = deepcopy(draft)
        invalid["claims"][0]["source_ids"] = ["S99"]
        outputs = [json.dumps(invalid), json.dumps(draft), '{"supported":[true]}']
        with patch.object(options, "structured_answers", True), patch.object(main.app.state, "retriever", retriever, create=True), \
                patch.object(ask_use_case, "generate_legal_answer", partial(legal_answers.generate_legal_answer, judge=True)), \
                patch.object(openrouter, "API_KEY", "test"), patch.object(legal_answers, "invoke", side_effect=outputs):
            response = TestClient(main.app).post("/ask", json={"question": "Sığorta ödənişi hansı müddətdə edilir?"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["evidence_status"], "sufficient")
        self.assertEqual(body["references"][0]["document_id"], metadata["document_id"])
        self.assertEqual(body["references"][0]["passage_id"], metadata["chunk_id"])
        self.assertEqual(body["references"][0]["source_url"], body["sources"][0]["url"])

    def test_unscoped_compulsory_coverage_requests_clarification(self):
        question = "İcbari sığorta nəyi əhatə edir?"
        retriever = Mock(spec=["search"])
        with patch.object(main.app.state, "retriever", retriever, create=True):
            response = TestClient(main.app).post("/ask", json={"question": question})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["intent"], "clarification")
        self.assertEqual(response.json()["sources"], [])
        retriever.search.assert_not_called()
        self.assertEqual(make_plan("İcbari tibbi sığorta nəyi əhatə edir?").intent, "insurance_question")

    def test_short_second_question_reaches_retrieval(self):
        prior = "What does compulsory medical insurance cover?"
        question = "What are the exceptions?"
        retriever = Mock(spec=["search", "documents"])
        retriever.search.return_value = ([], 0.0)
        with patch.object(main.app.state, "retriever", retriever, create=True):
            response = TestClient(main.app).post("/ask", json={"question": question, "history": [prior]})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.json().get("intent"), "out_of_scope")
        resolution = retriever.search.call_args.args[0]
        self.assertEqual(resolution.context, (prior,))
        self.assertIn("medical insurance", resolution.standalone)

    def test_ask_multipart_retains_api_shape_and_original_question(self):
        retriever = Mock(spec=["search", "documents"])
        chunks = [hit(str(i)) for i in range(3)]
        retriever.documents = [{"doc": "source.pdf", "chunks": chunks}]
        retriever.search.side_effect = [([chunk], 0.7) for chunk in chunks]
        with patch.object(main.app.state, "retriever", retriever, create=True), patch.object(options, "query_decomposition", True), \
                patch.object(ask_use_case, "answer_question", return_value="1. Cavab [S1]\n2. Cavab [S2]\n3. Cavab [S3]") as answer:
            response = TestClient(main.app).post("/ask", json={"question": MULTI})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([source["url"] for source in response.json()["sources"]],
                         [f"/documents/source.pdf/preview/{i}" for i in range(3)])
        self.assertEqual(answer.call_args.args[0], MULTI)
        self.assertEqual(answer.call_args.kwargs["source_parts"], [{"Q1"}, {"Q2"}, {"Q3"}])

    def test_conversation_needs_no_retriever(self):
        response = TestClient(main.app).post("/ask", json={"question": "Necəsən?"})
        self.assertEqual(response.json()["intent"], "general_conversation")
        self.assertEqual(response.json()["sources"], [])
