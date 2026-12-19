"""Settings of the question answering module, read from the environment and App/.env."""

import os
from pathlib import Path

from App.modules.rag.application.options import AnswerOptions, RetrievalSettings
from App.shared.infrastructure.environment import enabled


API_KEY = os.getenv("OPENROUTER_API_KEY") or os.getenv("EMBED_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "liquid/lfm-3-1.7b:free")
LLM_GENERATION_PROVIDER = os.getenv("LLM_GENERATION_PROVIDER", "openrouter").strip().lower()
if LLM_GENERATION_PROVIDER not in {"openrouter", "gemini"}:
    raise ValueError("LLM_GENERATION_PROVIDER must be openrouter or gemini")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite").strip()
# Time limits of provider calls that have to fail fast.
GEMINI_TIMEOUT_MS = int(os.getenv("GEMINI_TIMEOUT_MS", "12000"))
LLM_STRUCTURED_TIMEOUT_MS = int(os.getenv("LLM_STRUCTURED_TIMEOUT_MS", "12000"))
LLM_EXPANSION_TIMEOUT_MS = int(os.getenv("LLM_EXPANSION_TIMEOUT_MS", "8000"))
if min(GEMINI_TIMEOUT_MS, LLM_STRUCTURED_TIMEOUT_MS, LLM_EXPANSION_TIMEOUT_MS) < 1:
    raise ValueError("Provider timeouts must be positive")
LLM_CONTEXT_WINDOW = int(os.getenv("LLM_CONTEXT_WINDOW", "16384"))
LLM_MAX_OUTPUT_TOKENS = int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "1536"))
if not 0 < LLM_MAX_OUTPUT_TOKENS < LLM_CONTEXT_WINDOW:
    raise ValueError("LLM_MAX_OUTPUT_TOKENS must be positive and smaller than LLM_CONTEXT_WINDOW")
EMBED_MODEL = os.getenv("EMBED_MODEL", "intfloat/multilingual-e5-large")
EMBED_MODEL_REVISION = os.getenv("EMBED_MODEL_REVISION", "main")
EMBED_TARGET_TOKENS = int(os.getenv("EMBED_TARGET_TOKENS", "0"))
EMBED_OVERLAP_TOKENS = int(os.getenv("EMBED_OVERLAP_TOKENS", "24"))
if EMBED_TARGET_TOKENS and EMBED_TARGET_TOKENS < 32:
    raise ValueError("EMBED_TARGET_TOKENS must be zero or at least 32")
if EMBED_OVERLAP_TOKENS < 0:
    raise ValueError("EMBED_OVERLAP_TOKENS must be nonnegative")
APP_ENV = os.getenv("APP_ENV", "production").strip().lower()
QDRANT_MODE = os.getenv("QDRANT_MODE", "").strip().lower()
QDRANT_URL = os.getenv("QDRANT_URL", "")
QDRANT_PATH = os.getenv("QDRANT_PATH", "")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "")
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "insurance_chunks")
QDRANT_TIMEOUT_SECONDS = int(os.getenv("QDRANT_TIMEOUT_SECONDS", "30"))
if QDRANT_TIMEOUT_SECONDS < 1:
    raise ValueError("QDRANT_TIMEOUT_SECONDS must be positive")
INDEX_CHUNK_CHARS = int(os.getenv("INDEX_CHUNK_CHARS", "1200"))
CONTEXTUAL_HEADERS, LEGAL_EVIDENCE, STRUCTURED_ANSWERS, LEGAL_FAITHFULNESS = (
    os.getenv(name, "").casefold() in {"1", "true", "yes"}
    for name in ("CONTEXTUAL_HEADERS", "LEGAL_EVIDENCE", "STRUCTURED_ANSWERS", "LEGAL_FAITHFULNESS")
)
LEGAL_MIN_SUPPORTING_STAGES = int(os.getenv("LEGAL_MIN_SUPPORTING_STAGES", "1"))
LEGAL_RETRIEVAL_V2 = os.getenv("LEGAL_RETRIEVAL_V2", "").casefold() in {"1", "true", "yes"}
LEGAL_PROVISION_RETRIEVAL = os.getenv("LEGAL_PROVISION_RETRIEVAL", "").casefold() in {"1", "true", "yes"}
LEGAL_MULTIPART_COVERAGE = os.getenv("LEGAL_MULTIPART_COVERAGE", "").casefold() in {"1", "true", "yes"}
LEGAL_CLAIM_GUARDS = os.getenv("LEGAL_CLAIM_GUARDS", "").casefold() in {"1", "true", "yes"}
STAGED_LEGAL_SOURCES = os.getenv("STAGED_LEGAL_SOURCES", "").casefold() in {"1", "true", "yes"}
if not 1 <= LEGAL_MIN_SUPPORTING_STAGES <= 4:
    raise ValueError("LEGAL_MIN_SUPPORTING_STAGES must be between 1 and 4")
if INDEX_CHUNK_CHARS < 1:
    raise ValueError("INDEX_CHUNK_CHARS must be positive")
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")
RERANK_MODEL_REVISION = os.getenv("RERANK_MODEL_REVISION", "main")
QUERY_DECOMPOSITION, QUERY_ROUTING, QUERY_EXPANSION, QUERY_HYDE, INTENT_LLM_ENABLED = (
    os.getenv(name, "").casefold() in {"1", "true", "yes"}
    for name in ("QUERY_DECOMPOSITION", "QUERY_ROUTING", "QUERY_EXPANSION", "QUERY_HYDE", "INTENT_LLM_ENABLED")
)
RERANK_MODE = os.getenv("RERANK_MODE", "baseline")
RERANK_DEVICE = os.getenv("RERANK_DEVICE") or None
RERANK_BATCH_SIZE = int(os.getenv("RERANK_BATCH_SIZE", "8"))
RERANK_MAX_TOKENS = int(os.getenv("RERANK_MAX_TOKENS", "512"))
if RERANK_MODE not in {"baseline", "bge_safe"} or RERANK_BATCH_SIZE < 1 or RERANK_MAX_TOKENS < 32:
    raise ValueError("Invalid reranking mode, batch size, or token budget")
REDIS_URL = os.getenv("REDIS_URL", "").strip()
RERANK_CACHE_TTL_SECONDS = int(os.getenv("RERANK_CACHE_TTL_SECONDS", "86400"))
if RERANK_CACHE_TTL_SECONDS < 1:
    raise ValueError("RERANK_CACHE_TTL_SECONDS must be positive")
# How long the passages found for a question are reused. 0 searches every time. Needs REDIS_URL.
SEARCH_CACHE_TTL_SECONDS = int(os.getenv("SEARCH_CACHE_TTL_SECONDS", "300"))
# How long a request waits for an identical search that is already running, before it searches itself.
SEARCH_CACHE_WAIT_SECONDS = float(os.getenv("SEARCH_CACHE_WAIT_SECONDS", "5"))
if SEARCH_CACHE_TTL_SECONDS < 0 or not 0 <= SEARCH_CACHE_WAIT_SECONDS <= 60:
    raise ValueError("SEARCH_CACHE_TTL_SECONDS must not be negative and SEARCH_CACHE_WAIT_SECONDS must be between 0 and 60")
# The build that runs, set in the image. Part of the cache keys, so that a new build never reuses the results of another.
APP_REVISION = os.getenv("APP_REVISION", "").strip()
# Selected on the tuning split by evaluation/tune_bm25.py.
BM25_K1 = 0.3
BM25_B = 0.0
TOP_K = int(os.getenv("RETRIEVAL_TOP_K", "5"))
if not 1 <= TOP_K <= 50:
    raise ValueError("RETRIEVAL_TOP_K must be between 1 and 50")
TEXT_DIR = Path(os.getenv("INDEX_TEXT_DIR", "data/index"))


# These are read on every call.

def gemini_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def prepared_index_required() -> bool:
    return os.getenv("RAG_REQUIRE_PREPARED_INDEX") == "1"


def startup_diagnostics() -> bool:
    return os.getenv("RAG_STARTUP_DIAGNOSTICS") == "1"


def langfuse_enabled() -> bool:
    return bool(enabled("LANGFUSE_TRACING_ENABLED") and os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


def langfuse_endpoint() -> str | None:
    return os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")


class EnvironmentOptions(AnswerOptions):
    """Use case options of this deployment. The methods read the environment on every call."""

    def verified_release_enabled(self) -> bool:
        return enabled("LEGAL_VERIFIED_RELEASE")

    def source_authority_enabled(self) -> bool:
        return enabled("LEGAL_SOURCE_AUTHORITY")

    def retrieved_sources_enabled(self) -> bool:
        return os.getenv("RAG_RETRIEVED_SOURCES") == "1"

    def metrics_log_enabled(self) -> bool:
        return enabled("RAG_METRICS_LOG_ENABLED")


def answer_options() -> EnvironmentOptions:
    return EnvironmentOptions(
        top_k=TOP_K, context_window=LLM_CONTEXT_WINDOW, max_output_tokens=LLM_MAX_OUTPUT_TOKENS,
        intent_llm_enabled=INTENT_LLM_ENABLED,
        query_decomposition=QUERY_DECOMPOSITION, query_routing=QUERY_ROUTING,
        query_expansion=QUERY_EXPANSION, query_hyde=QUERY_HYDE,
        legal_evidence=LEGAL_EVIDENCE, structured_answers=STRUCTURED_ANSWERS, legal_faithfulness=LEGAL_FAITHFULNESS,
        legal_min_supporting_stages=LEGAL_MIN_SUPPORTING_STAGES, legal_retrieval_v2=LEGAL_RETRIEVAL_V2,
        legal_provision_retrieval=LEGAL_PROVISION_RETRIEVAL, legal_multipart_coverage=LEGAL_MULTIPART_COVERAGE,
        legal_claim_guards=LEGAL_CLAIM_GUARDS, staged_legal_sources=STAGED_LEGAL_SOURCES,
    )


def retrieval_settings() -> RetrievalSettings:
    defaults = RetrievalSettings()
    return RetrievalSettings(
        bm25_top_k=int(os.getenv("BM25_TOP_K", defaults.bm25_top_k)),
        vector_top_k=int(os.getenv("VECTOR_TOP_K", defaults.vector_top_k)),
        similarity_threshold=float(os.getenv("VECTOR_SIMILARITY_THRESHOLD", defaults.similarity_threshold)),
        bm25_weight=float(os.getenv("BM25_WEIGHT", defaults.bm25_weight)),
        vector_weight=float(os.getenv("VECTOR_WEIGHT", defaults.vector_weight)),
        rrf_k=int(os.getenv("RRF_K", defaults.rrf_k)),
        rerank_top_k=int(os.getenv("RERANK_TOP_K", defaults.rerank_top_k)),
    )
