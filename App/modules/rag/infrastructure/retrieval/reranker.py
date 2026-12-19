"""Cross-encoder reranking of retrieval candidates."""

from functools import lru_cache
from importlib.metadata import version
import json
import logging
import re
from threading import Lock

import numpy as np
from sentence_transformers import CrossEncoder

from App.modules.rag.application.ports import Cache
from App.modules.rag.application.services.retrieval import Candidate
from App.modules.rag.application.tracing import event
from App.modules.rag.domain.fingerprint import fingerprint
from App.modules.rag.infrastructure.config.settings import (
    RERANK_BATCH_SIZE, RERANK_CACHE_TTL_SECONDS, RERANK_DEVICE, RERANK_MAX_TOKENS, RERANK_MODE, RERANK_MODEL,
    RERANK_MODEL_REVISION,
)
from App.modules.rag.infrastructure.retrieval.bge_windows import bge_scores


log = logging.getLogger(__name__)


_model_lock = Lock()


def get_reranker() -> CrossEncoder:
    with _model_lock:  # a second thread waits for the model instead of loading it again
        return load_reranker()


@lru_cache(maxsize=1)
def load_reranker() -> CrossEncoder:
    return CrossEncoder(RERANK_MODEL, revision=RERANK_MODEL_REVISION, device=RERANK_DEVICE)


def reranker_passage(document: Candidate, content: str | None = None) -> str:
    content = document.page_content if content is None else content
    metadata = document.metadata
    chapter = metadata.get("chapter") or {}
    insurance_type = metadata.get("insurance_type")
    labels: dict[str | None, str] = {
        "medical": "tibbi sığorta", "social": "sosial sığorta",
        "agricultural": "aqrar sığorta", "occupational": "istehsalat sığortası",
        "compulsory": "icbari sığorta",
    }
    insurance_label = labels.get(insurance_type, insurance_type)
    section = metadata.get("section_title") or metadata.get("article_title")
    fields = [
        ("Sığorta növü", insurance_label),
        ("Hüquqi sənəd", metadata.get("law_name")),
        ("Sənədin nömrəsi", metadata.get("law_number")),
        ("Fəsil", chapter.get("title")),
        ("Bölmə", section if section and section not in content else None),
        ("Maddə", metadata.get("article_number") or metadata.get("article")),
        ("Bənd", metadata.get("clause")),
    ]
    context = [f"{label}: {value}" for label, value in fields if value]
    return "\n".join([*context, content])


def cross_encoder_scores(question: str, documents: list[Candidate], *, mode: str | None = None) -> np.ndarray:
    if (mode or RERANK_MODE) == "bge_safe":
        return bge_scores(get_reranker(), question, documents, reranker_passage,
                          max_tokens=RERANK_MAX_TOKENS, batch_size=RERANK_BATCH_SIZE)
    return np.asarray(get_reranker().predict([(question, reranker_passage(doc)) for doc in documents]))


def configuration() -> list:
    """Everything about the model that the scores depend on."""
    return [RERANK_MODEL, RERANK_MODEL_REVISION, RERANK_MODE, RERANK_DEVICE, RERANK_BATCH_SIZE, RERANK_MAX_TOKENS,
            *(version(name) for name in ("sentence-transformers", "transformers", "tokenizers", "torch"))]


def score_key(question: str, documents: list[Candidate]) -> str | None:
    """Hash everything the scores depend on, so any change leads to a new key. Batching makes the order matter too."""
    if not re.fullmatch(r"[0-9a-f]{40}", RERANK_MODEL_REVISION):
        return None  # a branch name such as "main" can point to another model tomorrow
    passages = [[document.page_content, reranker_passage(document)] for document in documents]
    return "rag:rerank-scores:1:" + fingerprint([configuration(), question, passages])


def stored_scores(value: bytes | None, count: int) -> np.ndarray | None:
    try:
        scores = np.asarray(json.loads(value), dtype=float) if value else None
    except (TypeError, ValueError):
        return None
    return scores if scores is not None and scores.shape == (count,) and np.isfinite(scores).all() else None


def rank_with_cross_encoder(question: str, documents: list[Candidate], *, cache: Cache | None = None) -> list[Candidate]:
    if len(documents) < 2:
        return documents
    key = score_key(question, documents) if cache else None
    scores = stored_scores(cache.get(key), len(documents)) if cache and key else None
    if scores is None:
        scores = cross_encoder_scores(question, documents)
        if scores.shape != (len(documents),) or not np.isfinite(scores).all():
            raise ValueError("Invalid reranker scores")
        if cache and key:
            cache.set(key, json.dumps([float(score) for score in scores]).encode(), ttl_seconds=RERANK_CACHE_TTL_SECONDS)
    for score, document in zip(scores, documents, strict=True):
        document.metadata["reranker_score"] = float(score)
    return [document for _, document in sorted(zip(scores, documents), key=lambda item: float(item[0]), reverse=True)]


def rerank_documents(question: str, documents: list[Candidate], *, cache: Cache | None = None) -> list[Candidate]:
    try:
        return rank_with_cross_encoder(question, documents, cache=cache)
    except Exception as exc:
        event("reranker_error", error_type=type(exc).__name__)
        log.warning("Reranker unavailable; using hybrid ranking (%s)", type(exc).__name__)
        return documents
