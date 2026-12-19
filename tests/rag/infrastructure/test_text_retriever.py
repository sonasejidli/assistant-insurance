import os
from unittest.mock import Mock, patch

import numpy as np

from App.modules.rag.application.options import RetrievalSettings
from App.modules.rag.application.services import retrieval
from App.modules.rag.domain.language import lexical
from App.modules.rag.infrastructure.config.settings import retrieval_settings
from App.modules.rag.infrastructure.retrieval import reranker, text_retriever
from tests.support import make_chunk, RetrieverCase, TERMINOLOGY


class TextRetrieverTests(RetrieverCase):
    def test_rerank_shortlist_includes_leading_single_branch_hits(self):
        self.retriever.settings = RetrievalSettings(rerank_top_k=4)
        chunk = self.chunks[0]
        self.retriever.chunks = [dict(chunk, doc=f"doc-{index}") for index in range(6)]
        candidates = [retrieval.Candidate(page_content=str(index), metadata={"index": index}) for index in range(6)]
        state = {"candidates": candidates, "lexical_rank": [5], "vector_rank": [4], "question": "Q", "k": 2}
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs[::-1]) as rank:
            result = self.retriever._rerank(state)
        self.assertEqual(rank.call_args.args[1], [candidates[index] for index in (0, 1, 4, 5)])
        self.assertEqual(result["candidates"], [candidates[index] for index in (5, 4, 1, 0, 2, 3)])
        self.assertIn("policyholder", lexical.expand_query("sığortalı", TERMINOLOGY))
        self.assertIn("policyholder", lexical.expand_query("sığortalının", TERMINOLOGY))
        self.assertIn("beneficiary", lexical.expand_query("faydalananın", TERMINOLOGY))
        self.assertIn("insurer", lexical.expand_query("страховщик", TERMINOLOGY))
        self.assertNotIn("policyholder", lexical.expand_query("страховщик", TERMINOLOGY))

    def test_expansion_does_not_replace_natural_language_embedding(self):
        self.embed.reset_mock()
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs):
            self.retriever.search("What are the insurer's obligations?")
        self.embed.assert_called_once_with(["What are the insurer's obligations?"], kind="query")

    def test_exact_article_lookup_does_not_use_embedding_or_prefix_match(self):
        self.embed.reset_mock()
        hits, score = self.retriever.search("What does Article 20.0.2 say?", filters={"insurance_type": "medical"})
        self.assertEqual(hits, [self.chunks[0]])
        self.assertEqual(score, 1.0)
        self.embed.assert_not_called()
        self.assertEqual(self.retriever.lookup_article("20", {"law": "999-IIIQ"}), self.chunks[:2])
        self.assertEqual(self.retriever.search("Article 99.1"), ([], 0.0))

    def test_multiple_articles_are_retrieved_fairly_and_missing_is_not_silently_ignored(self):
        hits, score = self.retriever.search("Compare Article 20.0.2 and Article 20.0.20")
        self.assertEqual([hit["metadata"]["clause"] for hit in hits[:2]], ["20.0.2", "20.0.20"])
        self.assertEqual(score, 1.0)
        self.assertEqual(self.retriever.search("Compare Article 20.0.2 and Article 99.1"), ([], 0.0))
        self.assertEqual(lexical.article_numbers("Compare articles 20.0.2 and 20.0.20"), ["20.0.2", "20.0.20"])
        self.assertEqual(lexical.article_numbers("Article 20.0.2 and 20.0.20"), ["20.0.2", "20.0.20"])

    def test_russian_article_query_uses_exact_lookup(self):
        self.embed.reset_mock()
        hits, score = self.retriever.search("Что означает статья 20.0.20?")
        self.assertEqual(hits, [self.chunks[1]])
        self.assertEqual(score, 1.0)
        self.embed.assert_not_called()

    def test_reranker_failure_falls_back_to_hybrid_order(self):
        with patch.object(reranker, "get_reranker", side_effect=RuntimeError("unavailable")):
            hits, score = self.retriever.search("insurance claim")
        self.assertEqual(len(hits), 3)
        self.assertGreater(score, 0)

    def test_search_limit_above_thirty_is_honored(self):
        chunks = [make_chunk(f"{index}.txt", str(index), None, f"document {index}", "medical", "Law")
                  for index in range(45)]
        vectors = np.tile(np.array([[1.0, 0.0]], dtype="float32"), (45, 1))
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", side_effect=lambda texts, kind: vectors if kind == "passage" else vectors[:1]
        ), patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs):
            retriever = text_retriever.TextRetriever(terminology=TERMINOLOGY)
            hits, _ = retriever.search("document", k=40)
        self.assertEqual(len(hits), 40)

    def test_the_version_names_the_index_and_the_settings(self):
        """Search results are kept under it, so results of another index or of other settings are never reused."""
        version = self.retriever.version
        self.assertRegex(version, "^[0-9a-f]{64}$")
        self.assertEqual(text_retriever.TextRetriever(terminology=TERMINOLOGY).version, version)
        other_settings = text_retriever.TextRetriever(RetrievalSettings(rerank_top_k=4), terminology=TERMINOLOGY)
        with patch.object(reranker, "RERANK_MAX_TOKENS", 64):
            other_reranker = text_retriever.TextRetriever(terminology=TERMINOLOGY)
        changed = [dict(self.chunks[0], text="Sığorta ödənişi verilir."), *self.chunks[1:]]
        with patch.object(text_retriever, "load_chunks", return_value=changed):
            other_corpus = text_retriever.TextRetriever(terminology=TERMINOLOGY)
        self.assertNotEqual(other_corpus.vector_index.collection, self.retriever.vector_index.collection)
        self.assertEqual(len({version, other_settings.version, other_reranker.version, other_corpus.version}), 4)

    def test_hybrid_filters_before_ranking_and_score_uses_only_filtered_hits(self):
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: list(reversed(docs))) as rerank:
            hits, score = self.retriever.search("insurance claim", filters={"insurance_type": "medical", "law": "999-IIIQ"})
        self.assertEqual({hit["doc"] for hit in hits}, {"medical.pdf"})
        self.assertLess(score, 0.3)
        self.assertEqual(len(rerank.call_args.args[1]), 2)

    def test_bm25_can_add_candidate_outside_top_vector_results(self):
        chunks = [make_chunk(f"{index}.txt", str(index), None, f"document {index}", "medical", "Law")
                  for index in range(40)]
        vectors = np.tile(np.array([[1.0, 0.0]], dtype="float32"), (40, 1))
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", side_effect=lambda texts, kind: vectors if kind == "passage" else vectors[:1]
        ), patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs):
            retriever = text_retriever.TextRetriever(RetrievalSettings(vector_top_k=30), terminology=TERMINOLOGY)
            lexical = np.zeros(40)
            lexical[39] = 2.0
            retriever.bm25.get_scores = Mock(return_value=lexical)
            hits, _ = retriever.search("lexical match", k=30)
        self.assertIn(chunks[39], hits)

    def test_hybrid_branches_honor_independent_limits_and_similarity_threshold(self):
        self.retriever.settings = RetrievalSettings(bm25_top_k=1, vector_top_k=2, similarity_threshold=0.5)
        question = "insurance payout"
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs):
            result = self.retriever.graph.invoke({"question": question, "k": 3})
        self.assertEqual(result["lexical_rank"], [0])
        self.assertEqual(result["vector_rank"], [2])
        self.assertEqual(result["hits"], [self.chunks[0], self.chunks[2]])

    def test_vector_branch_finds_a_candidate_without_lexical_overlap(self):
        self.retriever.settings = RetrievalSettings(bm25_top_k=1, vector_top_k=1)
        question = "Mənə nə vaxt kömək edəcəklər?"
        result = self.retriever.graph.invoke({"question": question, "k": 1})
        self.assertEqual(result["lexical_rank"], [])
        self.assertEqual(result["vector_rank"], [2])
        self.assertEqual(result["hits"], [self.chunks[2]])
        self.embed.assert_called_with([question], kind="query")

    def test_retrieval_weights_change_fusion_order(self):
        self.retriever.settings = RetrievalSettings(bm25_weight=0.5, vector_weight=2)
        result = self.retriever._fuse({"lexical_rank": [0], "vector_rank": [2]})
        self.assertEqual([candidate.metadata["index"] for candidate in result["candidates"]], [2, 0])

    def test_rrf_uses_stable_ids_and_one_contribution_per_branch(self):
        self.retriever.chunks = [
            {"doc": "law.pdf", "text": "Provision", "metadata": {
                "document_id": "doc-a", "chunk_id": "chunk-1", "page_number": 7, "article": "20",
            }},
            {"doc": "law.pdf", "text": "Duplicate provision", "metadata": {
                "document_id": "doc-a", "chunk_id": "chunk-1", "page_number": 7,
            }},
            {"doc": "other.pdf", "text": "Independent provision", "metadata": {
                "document_id": "doc-b", "chunk_id": "chunk-1",
            }},
        ]
        with patch.dict(os.environ, {"RRF_K": "3"}):
            self.retriever.settings = retrieval_settings()
        candidates = self.retriever._fuse({"lexical_rank": [0, 1, 2], "vector_rank": [2, 1]})["candidates"]
        self.assertEqual([candidate.metadata["index"] for candidate in candidates], [0, 2])
        self.assertAlmostEqual(candidates[0].metadata["rrf_score"], 1 / 4 + 1 / 5)
        self.assertAlmostEqual(candidates[1].metadata["rrf_score"], 1 / 6 + 1 / 4)
        self.assertEqual(candidates[0].metadata["page_number"], 7)
        self.assertEqual(candidates[0].metadata["article"], "20")
        self.assertEqual(candidates[0].metadata["document_id"], "doc-a")
        self.assertEqual(candidates[0].metadata["chunk_id"], "chunk-1")

    def test_bm25_recognizes_transliterated_inflected_and_translated_terms(self):
        for question in ("SIGORTA ODENISININ vaxtı", "sığorta ödənişinin vaxtı", "insurance payout"):
            with self.subTest(question=question):
                state = self.retriever._preprocess({"question": question})
                self.assertEqual(self.retriever._bm25({**state, "k": 5})["lexical_rank"][0], 0)

    def test_contextual_candidate_reaches_bm25_without_rewriting_semantic_query(self):
        question = "Sığorta pulunu nə vaxt alacağam?"
        with patch.object(text_retriever, "rerank_documents", side_effect=lambda question, documents: documents):
            hits, _ = self.retriever.search(question, k=1)
        self.assertEqual(hits, self.chunks[:1])
        self.embed.assert_called_with([question], kind="query")

    def test_ambiguous_query_keeps_both_interpretations_after_reranking(self):
        question = "Sığorta pulu nə qədərdir?"
        chunks = [{"doc": f"premium-{index}", "text": "Sığorta haqqı."} for index in range(32)]
        chunks.append({"doc": "payout", "text": "Sığorta ödənişi."})
        vectors = np.tile(np.array([[1.0, 0.0]], dtype="float32"), (len(chunks), 1))
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", side_effect=lambda texts, kind: vectors[:len(texts)]
        ), patch.object(
            text_retriever, "rerank_documents",
            side_effect=lambda question, docs: sorted(docs, key=lambda doc: doc.metadata["index"]),
        ):
            hits, _ = text_retriever.TextRetriever(terminology=TERMINOLOGY).search(question, k=2)
        self.assertEqual([hit["doc"] for hit in hits], ["premium-0", "payout"])

    def test_bm25_matches_nominal_forms_in_both_directions_and_preserves_semantic_query(self):
        for surface, lemma in (
            ("hesablanmasında", "hesablama"), ("hesablanması", "hesablama"),
            ("sığortanın", "sığorta"), ("ödənişlərdən", "ödəniş"),
            ("həddin", "hədd"), ("tariflərə", "tarif"),
        ):
            for question, passage in ((surface, lemma), (lemma, surface)):
                with self.subTest(question=question, passage=passage):
                    chunks = [{"doc": "match", "text": passage}, {"doc": "other", "text": "başqa mövzu"}]
                    vectors = np.array([[0.0, 1.0], [1.0, 0.0]], dtype="float32")
                    with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
                        text_retriever, "embed", side_effect=[vectors, vectors[1:]]
                    ) as embed_mock, patch.object(text_retriever, "rerank_documents", side_effect=lambda question, docs: docs):
                        hits, _ = text_retriever.TextRetriever(terminology=TERMINOLOGY).search(question, k=1)
                    self.assertEqual(hits, chunks[:1])
                    self.assertEqual(embed_mock.call_args.args, ([question],))

    def test_filter_applies_before_candidate_cutoff(self):
        chunks = [make_chunk(f"{index}.txt", str(index), None, f"document {index}",
                             "medical" if index == 39 else "social", "Law") for index in range(40)]
        vectors = np.array([[1.0, 0.0]] * 39 + [[0.1, 0.99 ** 0.5]], dtype="float32")
        with patch.object(text_retriever, "load_chunks", return_value=chunks), patch.object(
            text_retriever, "embed", side_effect=lambda texts, kind: vectors if kind == "passage" else vectors[:1]
        ):
            retriever = text_retriever.TextRetriever(terminology=TERMINOLOGY)
            hits, score = retriever.search("document", filters={"insurance_type": "medical"})
        self.assertEqual(hits, [chunks[39]])
        self.assertAlmostEqual(score, 0.1)

    def test_topic_and_law_filters(self):
        filters = {"insurance_type": "medical", "law": "TİBBİ", "topic": "exclusion"}
        hits, _ = self.retriever.search("Article 20.0.2", filters=filters)
        self.assertEqual(hits, [self.chunks[0]])
        self.assertEqual(self.retriever.search("Article 20.0.2", filters={"topic": "tariff"})[0], [self.chunks[2]])
        self.assertEqual(self.retriever.search("Article 20.0.2", filters={"topic": "deadline"})[0], [])

    def test_reranker_controls_final_order(self):
        question = "What are the exclusions?"
        with patch.object(reranker, "get_reranker") as get_reranker:
            get_reranker.return_value.predict.return_value = [0.1, 0.9, 0.3]
            hits, _ = self.retriever.search(f"insurance claim {question}", original_question=question)
        pairs = get_reranker.return_value.predict.call_args.args[0]
        self.assertTrue(pairs[1][1].endswith(hits[0]["text"]))
        self.assertTrue(all(used == f"insurance claim {question}" for used, _ in pairs))
        self.assertIn(f"Bənd: {hits[0]['metadata']['clause']}", pairs[1][1])
        self.assertIn(f"Hüquqi sənəd: {hits[0]['metadata']['law_name']}", pairs[1][1])
        self.assertIs(hits[0], next(chunk for chunk in self.chunks if chunk["text"] == hits[0]["text"]))

    def test_index_is_closed_when_a_later_step_fails(self):
        for step in ("RetrievalBM25", "StateGraph"):
            with (self.subTest(step=step), patch.object(text_retriever, "QdrantIndex") as index,
                  patch.object(text_retriever, step) as failing):
                failing.side_effect = failing.from_chunks.side_effect = MemoryError("too large")
                with self.assertRaisesRegex(MemoryError, "too large"):
                    text_retriever.TextRetriever(terminology=TERMINOLOGY)
                index.return_value.close.assert_called_once_with()

    def test_graph_receives_optional_trace_configuration(self):
        with patch.object(text_retriever, "tracing_config", return_value={"tags": ["test"]}):
            with patch.object(self.retriever.graph.graph, "invoke", wraps=self.retriever.graph.graph.invoke) as invoke:
                self.retriever.search("Article 20.0.2")
        self.assertEqual(invoke.call_args.kwargs["config"], {"tags": ["test"]})
