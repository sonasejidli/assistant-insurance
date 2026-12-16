"""Exercise the actual request path with offline, deterministic model boundaries."""

import json
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree

from App.modules.rag.application.capture import model_attempt, record, recording


def capture_case(case, documents, aliases, *, transport=None, provider=None):
    import numpy as np
    from starlette.requests import Request

    from App.modules.rag.application.options import RetrievalSettings
    from App.modules.rag.application.use_cases import ask_question
    from App.modules.rag.module import ask_use_case, legal_answers, options, query_planner, question_routes
    from App.modules.rag.infrastructure.llm import openrouter
    from App.modules.rag.infrastructure.retrieval import bm25, reranker, text_retriever
    from App.modules.rag.presentation import schemas

    chunks = [hit for doc in documents for hit in doc["chunks"]]
    fixture_order = [aliases[key] for key in case["dense_fixture"]]
    priorities = {pid: rank for rank, pid in enumerate(fixture_order)}
    retriever = text_retriever.TextRetriever.__new__(text_retriever.TextRetriever)
    retriever.chunks, retriever.documents = chunks, documents
    retriever.settings = RetrievalSettings()
    retriever.bm25 = bm25.RetrievalBM25.from_chunks(chunks)

    def dense(_vector, eligible, limit, *, exact=False, **_):
        results = sorted((priorities[chunks[index]["metadata"]["chunk_id"]], index) for index in eligible
                         if chunks[index]["metadata"]["chunk_id"] in priorities)
        return [(index, 1.0 / (rank + 1)) for rank, index in results[:limit]]

    retriever.vector_index = SimpleNamespace(search=dense)
    retriever.graph = retriever._build_graph()
    request = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace(retriever=retriever))})
    actual_generator = legal_answers.generate_legal_answer
    actual_resolver = ask_question.resolve_request

    def resolver(*args, **kwargs):
        resolved = actual_resolver(*args, **kwargs)
        record(resolved_context=list(resolved.context))
        return resolved

    def generator(*args, **kwargs):
        rendered, structured = actual_generator(*args, **kwargs)
        record(rendered=rendered, structured=structured.model_dump(mode="json"))
        return rendered, structured

    def scripted_provider(prompt, payload, **_):
        attempt = model_attempt("fixture-script", "structured-legal-1", prompt, payload)
        attempt["provider"] = "deterministic_fixture"
        if case.get("provider_failure"):
            attempt["status"] = "failed"
            attempt["error_type"] = "TimeoutError"
            raise TimeoutError("Synthetic fixture timeout")
        tags = ElementTree.fromstring("<packed>" + attempt["evidence_context"] + "</packed>")
        markers = {tag.get("chunk_id"): tag.get("id") for tag in tags}
        claims = [
            {"text": claim["text"], "source_ids": [markers.get(aliases[source], "S999") for source in claim["sources"]],
             **({"part": claim["part"]} if claim.get("part") else {})}
            for claim in case["scripted_claims"]
        ]
        output = json.dumps({"claims": claims, "evidence_status": case.get("scripted_status", "sufficient")},
                            ensure_ascii=False)
        if transform := case.get("_transform"):
            output = transform(output, payload)
        attempt.update(status="returned", output=output)
        return output

    experiments = {name: False for name in ("routing", "alternatives", "hyde", "reliability", "provision")}
    experiments["decompose_parts"] = case.get("decompose", False)
    config = {"model": "fixture-script", "model_boundary": "scripted", "dense_boundary": "scripted_candidates",
              "reranker_boundary": "scripted_scores", "judge_boundary": "scripted",
              "authority": True, "structured": True, "retrieval_settings": vars(retriever.settings),
              "top_k": 5, "experiments": experiments}
    with (
        recording() as capture,
        patch.dict("os.environ", {"LEGAL_SOURCE_AUTHORITY": "1", "RAG_METRICS_LOG_ENABLED": "0"}),
        patch.object(options, "top_k", 5),
        patch.object(options, "structured_answers", True),
        patch.object(options, "legal_multipart_coverage", False),
        patch.object(query_planner, "classify_intent_llm", return_value="insurance_question"),
        patch.object(ask_question, "resolve_request", resolver),
        patch.object(ask_use_case, "generate_legal_answer", generator),
        patch.object(query_planner, "query_experiments", return_value=experiments),
        patch.object(text_retriever, "embed", return_value=np.ones((1, 1))),
        patch.object(reranker, "cross_encoder_scores", side_effect=lambda _query, docs: np.asarray([
            float(-priorities.get(doc.metadata.get("chunk_id"), 999)) for doc in docs])),
        patch.object(openrouter, "API_KEY", openrouter.API_KEY if provider else "offline-fixture"),
        patch.object(openrouter, "LLM_MODEL", openrouter.LLM_MODEL if provider else "fixture-script"),
        patch.object(options, "legal_min_supporting_stages",
                     options.legal_min_supporting_stages if provider else 1),
        patch.object(options, "legal_claim_guards", options.legal_claim_guards if provider else False),
        patch.object(options, "context_window", options.context_window if provider else 16384),
        patch.object(options, "max_output_tokens", options.max_output_tokens if provider else 1536),
        patch.object(legal_answers, "invoke", provider or scripted_provider),
        patch.object(legal_answers, "judge_claims", legal_answers.judge_claims if provider else
                     lambda claims, _evidence: [case.get("judge", True)] * len(claims)),
    ):
        capture["configuration"] = config
        capture["history_input"] = case.get("history", [])
        capture["date_input"] = case.get("dates", {})
        question = schemas.Question(question=case["query"], language="az", history=capture["history_input"],
                                 case_dates=capture["date_input"])
        capture["response"] = transport(question, retriever) if transport else question_routes.ask(question, request)
    return capture
