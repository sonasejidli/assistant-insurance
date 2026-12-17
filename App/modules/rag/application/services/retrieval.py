"""Hybrid retrieval steps: exact lookup, two rankings, fusion, reranking and selection."""

from dataclasses import dataclass, field
from itertools import zip_longest
from typing import Any, TypedDict

from App.modules.rag.application.capture import current
from App.modules.rag.application.options import RetrievalSettings
from App.modules.rag.application.ports import LexicalIndex, SearchPipeline, VectorIndex
from App.modules.rag.application.tracing import event, retrieval_trace, stage_timing
from App.modules.rag.domain.language.lexical import ARTICLE_NUMBER, article_numbers, concept_token, lexical_query
from App.modules.rag.domain.language.terminology import InsuranceTerminology
from App.modules.rag.domain.legal.documents import searchable_text
from App.modules.rag.domain.legal.passages import passage_id
from App.modules.rag.domain.legal.provisions import matches_filters, provision_candidates, scoped_obligations
from App.modules.rag.domain.query.resolution import QueryResolution


@dataclass
class Candidate:
    """A passage on its way through fusion and reranking."""

    page_content: str
    metadata: dict[str, Any] = field(default_factory=dict)


class SearchState(TypedDict):
    """Each step returns the keys it adds. A step may only read what earlier steps have set."""

    question: str
    original_question: str
    dense_query: str
    dense_input_kind: str
    bm25_query: str
    rerank_query: str
    query_tokens: list[str]
    alternative_concepts: list[str]
    interpretation_hits: list[list[int]]
    eligible: list[int]
    lexical_rank: list[int]
    vector_rank: list[int]
    filters: dict
    article: str | None
    articles: list[str]
    k: int
    candidates: list[Candidate]
    hits: list[dict]
    score: float
    match_type: str
    vector_scores: dict[int, float]
    lexical_scores: dict[int, float]
    direct_provisions: list[int]
    query_vector: list[float]


class HybridRetrieval[Index: VectorIndex]:
    """The retrieval rules. An adapter supplies the indexes, the models and the pipeline that runs the steps."""

    settings: RetrievalSettings
    terminology: InsuranceTerminology
    chunks: list[dict]
    documents: list[dict]
    bm25: LexicalIndex
    vector_index: Index
    graph: SearchPipeline
    default_limit = 5
    provision_retrieval = False
    multipart_coverage = False

    def embed(self, texts: list[str], kind: str):
        raise NotImplementedError

    def rerank(self, question: str, documents: list[Candidate]) -> list[Candidate]:
        raise NotImplementedError

    def close(self):
        self.vector_index.close()

    def lookup_article(self, number: str, filters: dict | None = None) -> list[dict]:
        if not ARTICLE_NUMBER.fullmatch(number):
            raise ValueError("Invalid article number")
        return [chunk for chunk in self.chunks if matches_filters(chunk, filters) and
                (chunk.get("metadata") or {}).get("clause" if "." in number else "article") == number]

    def _record_ranks(self, stage, order, scores):
        if (capture := current.get()) is not None and capture["branches"]:
            capture["branches"][-1][stage] = [
                {"passage_id": passage_id(self.chunks[index]), "rank": rank, "score": scores.get(index)}
                for rank, index in enumerate(order, 1)
            ]

    @stage_timing("retrieval_preprocess", capture_only=True)
    def _preprocess(self, state: SearchState) -> dict:
        articles = [state["article"]] if state.get("article") else article_numbers(state.get("original_question", state["question"]))
        if articles:
            return {"articles": articles}
        filters = state.get("filters") or {}
        eligible = [index for index, chunk in enumerate(self.chunks) if matches_filters(chunk, filters)]
        tokens, alternatives = lexical_query(state.get("bm25_query", state["question"]), self.terminology)
        if (capture := current.get()) is not None and capture["branches"]:
            capture["branches"][-1]["bm25_tokens"] = tokens
        return {"articles": [], "eligible": eligible,
                "query_tokens": tokens,
                "alternative_concepts": alternatives}

    @stage_timing("exact_lookup", capture_only=True)
    def _exact_lookup(self, state: SearchState) -> dict:
        groups = [self.lookup_article(number, state.get("filters")) for number in state["articles"]]
        hits = []
        if all(groups):
            for group in zip_longest(*groups):
                for hit in group:
                    if hit is not None and not any(existing is hit for existing in hits):
                        hits.append(hit)
        return {"hits": hits[:state["k"]], "score": 1.0 if hits else 0.0, "match_type": "article"}

    @stage_timing("bm25")
    def _bm25(self, state: SearchState) -> dict:
        if not state["eligible"] or not state["query_tokens"]:
            self._record_ranks("bm25", (), {})
            return {"lexical_rank": [], "interpretation_hits": []}
        scores = self.bm25.get_scores(state["query_tokens"])
        order = sorted((index for index in state["eligible"] if scores[index] > 0),
                       key=lambda index: -scores[index])[:self.settings.bm25_top_k]
        interpretation_hits = []
        for key in state.get("alternative_concepts", []):
            token = concept_token(key)
            matches = [index for index in order if token in self.bm25.doc_freqs[index]]
            if matches:
                interpretation_hits.append(matches[:state["k"]])
        scores = {index: float(scores[index]) for index in order}
        self._record_ranks("bm25", order, scores)
        return {"lexical_rank": order, "interpretation_hits": interpretation_hits, "lexical_scores": scores}

    @stage_timing("dense")
    def _vector_search(self, state: SearchState) -> dict:
        eligible = state["eligible"]
        if not eligible:
            self._record_ranks("dense", (), {})
            return {"vector_rank": [], "vector_scores": {}}
        query = self.embed([state.get("dense_query", state["question"])], kind=state.get("dense_input_kind", "query"))[0].tolist()
        ranked = self.vector_index.search(query, eligible, self.settings.vector_top_k,
                                          score_threshold=self.settings.similarity_threshold)
        self._record_ranks("dense", (index for index, _ in ranked), dict(ranked))
        return {"query_vector": query, "vector_rank": [index for index, _ in ranked],
                "vector_scores": dict(ranked)}

    def _chunk_key(self, index: int) -> tuple[str, str | int]:
        chunk = self.chunks[index]
        metadata = chunk.get("metadata") or {}
        return metadata.get("document_id") or chunk["doc"], metadata.get("chunk_id") or index

    @stage_timing("rrf")
    def _fuse(self, state: SearchState) -> dict:
        scores = {}
        representatives = {}
        for order, weight in ((state["lexical_rank"], self.settings.bm25_weight),
                              (state["vector_rank"], self.settings.vector_weight)):
            if not weight:
                continue
            seen = set()
            for rank, index in enumerate(order, start=1):
                key = self._chunk_key(index)
                if key in seen:
                    continue
                seen.add(key)
                representatives.setdefault(key, index)
                scores[key] = scores.get(key, 0.0) + weight / (self.settings.rrf_k + rank)
        candidates = []
        direct: list[int] = (provision_candidates(state["question"], self.chunks, state["eligible"])
                             if self.provision_retrieval else [])
        if self.multipart_coverage:
            direct = list(dict.fromkeys([*direct, *(scoped_obligations(state["question"], self.chunks, state["eligible"]) or [])]))
        preferred = [self._chunk_key(index) for index in direct]
        for key, index in zip(preferred, direct, strict=True):
            representatives.setdefault(key, index)
        order = list(dict.fromkeys([*preferred, *sorted(scores, key=scores.__getitem__, reverse=True)]))
        for key in order:
            index = representatives[key]
            chunk = self.chunks[index]
            metadata = {
                **(chunk.get("metadata") or {}),
                **{field: chunk[field] for field in ("note_ids", "references") if field in chunk},
                "doc": chunk["doc"], "index": index, "rrf_score": scores.get(key),
            }
            candidates.append(Candidate(page_content=searchable_text(chunk), metadata=metadata))
        if current.get() is not None:
            self._record_ranks("fusion", [representatives[key] for key in order],
                               {representatives[key]: scores.get(key) for key in order})
        return {"candidates": candidates, "match_type": "hybrid", "direct_provisions": direct}

    @stage_timing("reranker")
    def _rerank(self, state: SearchState) -> dict:
        candidates = state["candidates"]
        depth = max(self.settings.rerank_top_k, state.get("k", self.default_limit))
        # RRF can place a strong single-branch hit below candidates that appear in both branches.
        reserve = min(4, depth // 4)
        leading = set()
        if self.settings.bm25_weight:
            leading.update(self._chunk_key(index) for index in state["lexical_rank"][:reserve])
        if self.settings.vector_weight:
            leading.update(self._chunk_key(index) for index in state["vector_rank"][:reserve])
        keyed = [(self._chunk_key(doc.metadata["index"]), doc) for doc in candidates]
        shortlist = {key for key, _ in keyed if key in leading}
        for key, _ in keyed:
            if len(shortlist) >= depth:
                break
            shortlist.add(key)
        selected, tail = [], []
        for key, doc in keyed:
            (selected if key in shortlist else tail).append(doc)
        ranked = self.rerank(state.get("rerank_query", state["question"]), selected)
        final = candidates if ranked is selected else [*ranked, *tail]
        if current.get() is not None:
            self._record_ranks("reranked", [doc.metadata["index"] for doc in final],
                               {doc.metadata["index"]: doc.metadata.get("reranker_score") for doc in final})
        return {"candidates": final}

    @stage_timing("retrieval_selection", capture_only=True)
    def _select_context(self, state: SearchState) -> dict:
        order = [document.metadata["index"] for document in state["candidates"]]
        positions = {index: rank for rank, index in enumerate(order)}
        representatives = {self._chunk_key(index): index for index in order}
        reserved = set()
        if state["k"] > 1 and self.settings.bm25_weight:
            for matches in state["interpretation_hits"]:
                present = [representatives[key] for index in matches if (key := self._chunk_key(index)) in representatives]
                if present:
                    reserved.add(min(present, key=positions.__getitem__))
        chosen = sorted(reserved, key=positions.__getitem__)[:state["k"]]
        chosen.extend(index for index in order if index not in reserved)
        direct = [representatives[self._chunk_key(i)] for i in state.get("direct_provisions", [])
                  if self._chunk_key(i) in representatives]
        if direct:
            indexes = list(dict.fromkeys([*direct, *chosen]))[:state["k"]]
        else:
            indexes = sorted(chosen[:state["k"]], key=positions.__getitem__)
        scores = {self._chunk_key(index): score for index, score in state["vector_scores"].items()}
        missing = [index for index in indexes if self._chunk_key(index) not in scores]
        if missing and "query_vector" in state:
            scores.update((self._chunk_key(index), score) for index, score in self.vector_index.search(
                state["query_vector"], missing, len(missing), exact=True, score_threshold=self.settings.similarity_threshold,
            ))
        return {"hits": [self.chunks[index] for index in indexes],
                "score": max((scores[key] for key in map(self._chunk_key, indexes) if key in scores), default=0.0)}

    @stage_timing("retrieval")
    def search(self, question: str | QueryResolution, k: int | None = None, filters: dict | None = None,
               article: str | None = None, *, original_question: str | None = None) -> tuple[list[dict], float]:
        query = question if isinstance(question, QueryResolution) else QueryResolution(original_question or question, question)
        if query.standalone is None:
            raise ValueError("A standalone search query is required")
        k = self.default_limit if k is None else k
        branch = None
        if (capture := current.get()) is not None:
            branch = {"query": query.standalone, "normalized_query": query.normalized,
                      "bm25_query": query.bm25_query, "dense_query": query.dense_query, "rerank_query": query.rerank_query,
                      "filters": filters or {}, "limit": k, "dense_input_kind": "passage" if query.dense_hypothesis else "query",
                      "status": "started"}
            capture["branches"].append(branch)
        try:
            result = self.graph.invoke({"question": query.standalone, "original_question": query.original,
                                        "dense_query": query.dense_query, "bm25_query": query.bm25_query,
                                        "rerank_query": query.rerank_query,
                                        "dense_input_kind": "passage" if query.dense_hypothesis else "query",
                                        "k": k, "filters": filters or {}, "article": article})
        except Exception as exc:
            if branch is not None:
                branch.update(status="failed", error_type=type(exc).__name__)
            raise
        if branch is not None:
            branch.update(status="returned", match_type=result.get("match_type"),
                          selected=[passage_id(hit) for hit in result["hits"]])
        event("retrieval_results", bm25=[(i, result.get("lexical_scores", {}).get(i)) for i in result.get("lexical_rank", [])[:50]],
              dense=list(result.get("vector_scores", {}).items())[:50],
              ranked=[(doc.metadata["index"], doc.metadata.get("rrf_score"), doc.metadata.get("reranker_score"))
                      for doc in result.get("candidates", [])[:50]],
              parents=[(hit.get("metadata") or {}).get("chunk_id") for hit in result["hits"]])
        if (trace := retrieval_trace.get()) is not None:
            stages = {name: {index: rank for rank, index in enumerate(result.get(field, []), 1)}
                      for name, field in (("bm25", "lexical_rank"), ("dense", "vector_rank"))}
            by_index = {doc.metadata["index"]: (position, doc.metadata)
                        for position, doc in enumerate(result.get("candidates", []), 1)}
            hits_by_id = {id(chunk): index for index, chunk in enumerate(self.chunks)}
            for rank, hit in enumerate(result["hits"], 1):
                index = hits_by_id[id(hit)]
                position, scores = by_index.get(index, (None, {}))
                trace.setdefault(self._chunk_key(index), []).append({
                    "query": query.standalone, "rank": rank, "match_type": result.get("match_type"),
                    "bm25_rank": stages["bm25"].get(index), "dense_parent_rank": stages["dense"].get(index),
                    "candidate_rank_after_rerank": position,
                    "bm25_score": result.get("lexical_scores", {}).get(index),
                    "dense_score": result.get("vector_scores", {}).get(index),
                    "rrf_score": scores.get("rrf_score"), "reranker_score": scores.get("reranker_score"),
                })
        return result["hits"], result["score"]
