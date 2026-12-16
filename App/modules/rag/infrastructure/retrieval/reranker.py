"""Cross-encoder reranking of retrieval candidates."""

from functools import lru_cache
import logging

import numpy as np
from sentence_transformers import CrossEncoder

from App.modules.rag.application.services.retrieval import Candidate
from App.modules.rag.application.tracing import event
from App.modules.rag.infrastructure.config.settings import (
    RERANK_BATCH_SIZE, RERANK_DEVICE, RERANK_MAX_TOKENS, RERANK_MODE, RERANK_MODEL,
    RERANK_MODEL_REVISION,
)
from App.modules.rag.infrastructure.retrieval.bge_windows import bge_scores


log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_reranker() -> CrossEncoder:
    return CrossEncoder(RERANK_MODEL, revision=RERANK_MODEL_REVISION, device=RERANK_DEVICE)


def reranker_passage(document: Candidate, content: str | None = None) -> str:
    content = document.page_content if content is None else content
    metadata = document.metadata
    chapter = metadata.get("chapter") or {}
    insurance_type = metadata.get("insurance_type")
    insurance_label = {
        "medical": "tibbi sığorta", "social": "sosial sığorta",
        "agricultural": "aqrar sığorta", "occupational": "istehsalat sığortası",
        "compulsory": "icbari sığorta",
    }.get(insurance_type, insurance_type)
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


def rank_with_cross_encoder(question: str, documents: list[Candidate]) -> list[Candidate]:
    if len(documents) < 2:
        return documents
    scores = cross_encoder_scores(question, documents)
    if scores.shape != (len(documents),) or not np.isfinite(scores).all():
        raise ValueError("Invalid reranker scores")
    for score, document in zip(scores, documents, strict=True):
        document.metadata["reranker_score"] = float(score)
    return [document for _, document in sorted(zip(scores, documents), key=lambda item: float(item[0]), reverse=True)]


def rerank_documents(question: str, documents: list[Candidate]) -> list[Candidate]:
    try:
        return rank_with_cross_encoder(question, documents)
    except Exception as exc:
        event("reranker_error", error_type=type(exc).__name__)
        log.warning("Reranker unavailable; using hybrid ranking (%s)", type(exc).__name__)
        return documents
