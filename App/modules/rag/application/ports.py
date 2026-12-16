"""Interfaces the use cases need. Infrastructure implements them."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from App.modules.rag.domain.answers.recovery import DeliveryFailure


@dataclass(frozen=True)
class ModelReply:
    text: str
    response_metadata: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def finish_reason(self):
        return self.response_metadata.get("finish_reason")


# What a call is for. The adapter chooses timeouts and reasoning effort for each.
ModelProfile = Literal["answer", "structured", "query_expansion", "classification"]


class Chat(Protocol):
    def __call__(self, system: str | None, content: str, *, purpose: str, attempt: dict | None = None) -> ModelReply: ...


class LanguageModel(Protocol):
    @property
    def name(self) -> str: ...

    def configured(self) -> bool: ...

    def chat(self, profile: ModelProfile, *, max_tokens: int) -> Chat: ...


class DraftModel(Protocol):
    """An alternative provider that writes structured drafts."""

    def enabled(self) -> bool: ...

    def generate(self, prompt: str, data: str, *, schema: type, tokens: int) -> str: ...


class DraftRequestFailed(RuntimeError):
    def __init__(self, delivery_failure: DeliveryFailure):
        super().__init__(delivery_failure)
        self.delivery_failure = delivery_failure


class IncompleteDraft(ValueError):
    """The provider did not finish a non-empty answer draft."""


class FailureReporter(Protocol):
    """Record a provider failure and classify it for the reader."""

    def __call__(self, exc: Exception, stage: str, *, fallback: DeliveryFailure = "internal_error") -> DeliveryFailure: ...


class VectorIndex(Protocol):
    def search(self, vector: list[float], eligible: list[int], limit: int, *, exact: bool = False,
               score_threshold: float | None = None) -> list[tuple[int, float]]: ...

    def close(self) -> None: ...


class PreparedIndex(VectorIndex, Protocol):
    collection: str
    index_by_id: dict[str, int]
    embedding_fingerprint: str


class LexicalIndex(Protocol):
    doc_freqs: Sequence[dict[str, int]]

    def get_scores(self, query: list[str]) -> Sequence[float]: ...


class Cache(Protocol):
    """Keeps values for a limited time. A value may be missing at any moment, and failures never reach the caller."""

    def get(self, key: str) -> bytes | None: ...

    def set(self, key: str, value: bytes, *, ttl_seconds: int) -> None: ...

    def close(self) -> None: ...


class SearchPipeline(Protocol):
    def invoke(self, state: dict, config: dict | None = None) -> dict: ...


class Retriever(Protocol):
    chunks: list[dict]
    documents: list[dict]

    def search(self, question, k: int = ..., filters: dict | None = None, article: str | None = None) -> tuple[list[dict], float]: ...

    def lookup_article(self, number: str, filters: dict | None = None) -> list[dict]: ...


# Returns the retriever opened at startup. Use cases ask for it on every request.
RetrieverProvider = Callable[[], Retriever]


class PreparedRetriever(Protocol):
    documents: list[dict]
    vector_index: PreparedIndex


class DocumentFiles(Protocol):
    def pdf_path(self, filename: str) -> Path | None: ...

    def pdf_pages(self, path: Path) -> list[str]: ...


class LegalCatalogs(Protocol):
    def source_authority(self) -> dict: ...

    def verified_release(self) -> tuple[dict, dict]:
        """Return the trusted question profiles and the verifier policy."""
        ...


TraceExporter = Callable[[dict], None]
