"""Settings that change how the use cases behave. The composition root supplies the values."""

from dataclasses import dataclass
from math import isfinite


@dataclass
class AnswerOptions:
    top_k: int = 5
    context_window: int = 16384
    max_output_tokens: int = 1536
    intent_llm_enabled: bool = False
    query_decomposition: bool = False
    query_routing: bool = False
    query_expansion: bool = False
    query_hyde: bool = False
    legal_evidence: bool = False
    structured_answers: bool = False
    legal_faithfulness: bool = False
    legal_min_supporting_stages: int = 1
    legal_retrieval_v2: bool = False
    legal_provision_retrieval: bool = False
    legal_multipart_coverage: bool = False
    legal_claim_guards: bool = False
    staged_legal_sources: bool = False

    # These are asked on every request, so a deployment can derive them from live configuration.
    def verified_release_enabled(self) -> bool:
        return False

    def source_authority_enabled(self) -> bool:
        return False

    def retrieved_sources_enabled(self) -> bool:
        return False

    def metrics_log_enabled(self) -> bool:
        return False


@dataclass(frozen=True)
class RetrievalSettings:
    bm25_top_k: int = 50
    vector_top_k: int = 50
    similarity_threshold: float = 0.0
    bm25_weight: float = 1.0
    vector_weight: float = 1.0
    rrf_k: int = 60
    rerank_top_k: int = 24

    def __post_init__(self):
        if min(self.bm25_top_k, self.vector_top_k, self.rerank_top_k) < 1:
            raise ValueError("BM25_TOP_K, VECTOR_TOP_K and RERANK_TOP_K must be positive")
        if self.rrf_k < 0:
            raise ValueError("RRF_K must be nonnegative")
        if not -1 <= self.similarity_threshold <= 1:
            raise ValueError("VECTOR_SIMILARITY_THRESHOLD must be between -1 and 1")
        weights = (self.bm25_weight, self.vector_weight)
        if any(not isfinite(weight) or weight < 0 for weight in weights) or not any(weights):
            raise ValueError("Retrieval weights must be finite, nonnegative and include a positive weight")
