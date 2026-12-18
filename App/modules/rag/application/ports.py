"""Interfaces the use cases need. Infrastructure implements them."""

from collections.abc import Callable, Mapping, Sequence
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
    @property
    def collection(self) -> str: ...

    @property
    def index_by_id(self) -> Mapping[str, int]: ...

    @property
    def embedding_fingerprint(self) -> str: ...


class Scores(Protocol):
    """One score per passage. A list or a NumPy array will do."""

    def __getitem__(self, index: int, /) -> float: ...


class LexicalIndex(Protocol):
    @property
    def doc_freqs(self) -> Sequence[Mapping[str, int]]: ...

    def get_scores(self, query: list[str]) -> Scores: ...


class Cache(Protocol):
    """Keeps values for a limited time. A value may be missing at any moment, and failures never reach the caller."""

    def get(self, key: str) -> bytes | None: ...

    def set(self, key: str, value: bytes, *, ttl_seconds: int) -> None: ...

    def claim(self, key: str, *, ttl_seconds: int) -> bool:
        """Mark a piece of work as started. False when another process holds the mark, so its result may be awaited.

        True also when the cache cannot be asked: the caller then does the work itself.
        """
        ...

    def release(self, key: str) -> None: ...

    def close(self) -> None: ...


class SearchPipeline(Protocol):
    """Runs the retrieval steps on a state and returns the completed state."""

    def invoke(self, state: dict[str, Any], /) -> dict[str, Any]: ...


class Retriever(Protocol):
    chunks: list[dict]
    documents: list[dict]
    # Names the index that is served and every setting the results depend on. Results kept under another name are not reused.
    version: str

    def search(self, question, k: int = ..., filters: dict | None = None, article: str | None = None) -> tuple[list[dict], float]: ...

    def lookup_article(self, number: str, filters: dict | None = None) -> list[dict]: ...


# Returns the open retriever and raises an error when there is none. Use cases ask for it on every request.
RetrieverProvider = Callable[[], Retriever]


class PreparedRetriever(Protocol):
    @property
    def documents(self) -> list[dict]: ...

    @property
    def vector_index(self) -> PreparedIndex: ...


class DocumentFiles(Protocol):
    def pdf_path(self, filename: str) -> Path | None: ...

    def pdf_pages(self, path: Path) -> list[str]: ...


class LegalCatalogs(Protocol):
    def source_authority(self) -> dict: ...

    def verified_release(self) -> tuple[dict, dict]:
        """Return the trusted question profiles and the verifier policy."""
        ...


TraceExporter = Callable[[dict], None]
