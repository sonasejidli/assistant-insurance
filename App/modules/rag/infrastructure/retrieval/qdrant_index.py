"""Qdrant-backed semantic index for a versioned corpus of legal passages."""

import json
import logging
import re
from collections import defaultdict
from contextlib import nullcontext
from itertools import takewhile
from pathlib import Path
from threading import RLock
from time import sleep
from urllib.parse import quote
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
import numpy as np
from qdrant_client import QdrantClient, models
from qdrant_client.common.client_exceptions import ResourceExhaustedResponse
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from App.modules.rag.domain.fingerprint import fingerprint
from App.modules.rag.domain.legal.documents import APP_METADATA
from App.modules.rag.infrastructure.config.qdrant import resolve_mode
from App.modules.rag.infrastructure.config.settings import (
    APP_ENV, QDRANT_API_KEY, QDRANT_COLLECTION, QDRANT_MODE, QDRANT_PATH, QDRANT_TIMEOUT_SECONDS, QDRANT_URL,
    prepared_index_required,
)
from App.modules.rag.infrastructure.telemetry.startup import startup_stage


log = logging.getLogger(__name__)
BATCH_SIZE = 128
# Vectors are uploaded after each encoding batch, so an interrupted build loses at most one batch.
ENCODE_BATCH_SIZE = 512
# A reader waits for a search, so it gets less time and fewer attempts than index building.
SEARCH_TIMEOUT_SECONDS = 5
SEARCH_RETRY_DELAYS = (0.2,)
INDEX_RETRY_DELAYS = (0.5, 2.0, 5.0)
# Alias suffixes for the collection in use and the one it replaced.
ACTIVE, PREVIOUS = "active", "previous"


class IndexNotReady(RuntimeError):
    """The index for this application version has not been prepared."""


def is_transient(exc: Exception) -> bool:
    """Whether the same request may succeed shortly. Every request made here is safe to repeat."""
    if isinstance(exc, UnexpectedResponse):
        return exc.status_code in {429, 502, 503, 504}
    if isinstance(exc, ResponseHandlingException):
        return isinstance(exc.source, httpx.TransportError)
    return isinstance(exc, ResourceExhaustedResponse)


def with_retries(operation, *args, delays=INDEX_RETRY_DELAYS, retry_timeouts=True, **kwargs):
    for delay in delays:
        try:
            return operation(*args, **kwargs)
        except Exception as exc:
            timed_out = isinstance(getattr(exc, "source", None), httpx.TimeoutException)
            if not is_transient(exc) or (timed_out and not retry_timeouts):
                raise
            log.warning("Qdrant request failed (%s), retrying in %.1fs", type(getattr(exc, "source", exc)).__name__, delay,
                        extra={"event": "qdrant_retry"})
        sleep(delay)
    return operation(*args, **kwargs)


def qdrant_mode() -> str:
    return resolve_mode(QDRANT_MODE, url=QDRANT_URL, path=QDRANT_PATH, api_key=QDRANT_API_KEY, app_env=APP_ENV)


def connect(mode: str) -> QdrantClient:
    if mode == "memory":
        return QdrantClient(":memory:")
    if mode == "local":
        return QdrantClient(path=QDRANT_PATH)
    client = QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY or None, timeout=QDRANT_TIMEOUT_SECONDS)
    try:
        with_retries(client.get_collections)
    except Exception as exc:
        client.close()
        if isinstance(exc, UnexpectedResponse) and exc.status_code in {401, 403}:
            raise RuntimeError("Qdrant rejected QDRANT_API_KEY") from exc
        raise RuntimeError(f"Cannot use the Qdrant server at QDRANT_URL ({type(getattr(exc, 'source', exc)).__name__})") from exc
    return client


class LocalClients:
    """Shares one client per local folder, because Qdrant locks a folder for a single client.

    The client closes with its last user. Another process still needs a Qdrant server.
    """

    def __init__(self):
        self.lock = RLock()
        self.entries: dict[Path, tuple[QdrantClient, int]] = {}

    def acquire(self, folder: Path) -> QdrantClient:
        with self.lock:
            client, users = self.entries.get(folder) or (connect("local"), 0)
            self.entries[folder] = client, users + 1
            return client

    def release(self, folder: Path) -> None:
        with self.lock:
            client, users = self.entries.pop(folder)
            if users > 1:
                self.entries[folder] = client, users - 1
            else:
                client.close()


local_clients = LocalClients()


def aliases(client: QdrantClient) -> dict[str, str]:
    """Return the collection behind each of this application's aliases."""
    names = {f"{QDRANT_COLLECTION}_{role}": role for role in (ACTIVE, PREVIOUS)}
    return {names[item.alias_name]: item.collection_name for item in with_retries(client.get_aliases).aliases
            if item.alias_name in names}


def differences(stored: dict, current: dict, path: str = "") -> dict[str, tuple]:
    """Map each changed setting to its stored and current value."""
    changed = {}
    for key in sorted(stored.keys() | current.keys()):
        old, new = stored.get(key), current.get(key)
        if isinstance(old, dict) and isinstance(new, dict):
            changed.update(differences(old, new, f"{path}{key}."))
        elif old != new:
            changed[path + key] = (old, new)
    return changed


class QdrantIndex:
    """Vector search over one collection.

    An index on a server is only built when `build` is set, because building takes long and the API must not wait for it.
    `python -m App.prepare_index` does that. Local and in-memory indexes are built on first use.
    """

    def __init__(self, chunks, texts, embed, *, configuration, passages=None, build=None):
        self.closed = False
        mode = qdrant_mode()
        self.exact_only = prepared_index_required()
        self.on_server = mode == "server"
        self.build = build if build is not None else not self.on_server and not self.exact_only
        self.embedding_fingerprint = fingerprint(configuration)
        self.collection_metadata = {"embedding_fingerprint": self.embedding_fingerprint,
                                    "embedding_configuration": configuration}
        self.dimensions = configuration["dimensions"]
        self.local_folder = Path(QDRANT_PATH).resolve() if mode == "local" else None
        # Indexes that share a folder are prepared one at a time, so the second one finds the first one's work.
        with local_clients.lock if self.local_folder else nullcontext():
            with startup_stage("qdrant_client"):
                self.client = local_clients.acquire(self.local_folder) if self.local_folder else connect(mode)
            try:
                self._initialize(chunks, texts, embed, passages)
            except Exception:
                self.close()
                raise

    def _initialize(self, chunks, texts, embed, passages):
        if not chunks or len(chunks) != len(texts):
            raise ValueError("Qdrant indexing requires one embedding input per chunk")
        ids_by_doc = defaultdict(list)
        payloads = []
        for index, chunk in enumerate(chunks):
            info = {key: value for key, value in (chunk.get("metadata") or {}).items() if key not in APP_METADATA}
            name = chunk["doc"]
            document_id = info.get("document_id") or str(uuid5(NAMESPACE_URL, f"insurance-document:{name}"))
            chunk_id = info.get("chunk_id") or str(uuid5(NAMESPACE_URL, f"{document_id}:{len(ids_by_doc[name])}"))
            ids_by_doc[name].append(chunk_id)
            payloads.append({
                **info, "document_id": document_id, "document_name": name,
                "document_type": info.get("document_type") or name.rpartition(".")[2].lower() or None,
                "page_number": info.get("page_number"),
                "section_title": info.get("section_title") or info.get("article_title"),
                "article_number": info.get("article_number") or info.get("article"),
                "chunk_id": chunk_id, "original_text": info.get("original_text", chunk["text"]),
                "index": index, "text": chunk["text"], "note_ids": chunk.get("note_ids", []),
            })
        for chunk, payload in zip(chunks, payloads):
            point_ids = ids_by_doc[chunk["doc"]]
            payload["references"] = [
                {**reference, "source_chunk_id": payload["chunk_id"],
                 "target_chunk_id": point_ids[target] if (target := reference["target_chunk"]) is not None else None}
                for reference in chunk.get("references", [])
            ]
            if payload["document_type"] == "pdf":
                payload["source_url"] = f"/documents/{quote(chunk['doc'], safe='')}/pdf"
                if page := payload["page_number"]:
                    payload["source_url"] += f"#page={page}"
        self.point_ids = [payload["chunk_id"] for payload in payloads]
        if len(set(self.point_ids)) != len(self.point_ids):
            raise ValueError("Qdrant indexing requires unique parent chunk IDs")
        self.ids_by_parent = [[point_id] for point_id in self.point_ids]
        if passages is not None:
            child_payloads, child_texts = [], []
            for parent, parts in zip(payloads, passages, strict=True):
                parent_id = parent["chunk_id"]
                ids = []
                for ordinal, part in enumerate(parts):
                    point_id = parent_id if ordinal == 0 else str(
                        uuid5(NAMESPACE_URL, f"{parent_id}:embedding:{part.start}:{part.end}")
                    )
                    ids.append(point_id)
                    child_payloads.append({
                        **parent, "chunk_id": point_id, "parent_chunk_id": parent_id,
                        "child_ordinal": ordinal, "child_count": len(parts),
                        "child_start": part.start, "child_end": part.end,
                        "embedding_text": part.text, "original_embedding_tokens": part.original_tokens,
                        "embedded_tokens": part.embedded_tokens,
                    })
                    child_texts.append(part.text)
                self.ids_by_parent[parent["index"]] = ids
            payloads, texts = child_payloads, child_texts
        self.index_by_id = {point_id: index for index, ids in enumerate(self.ids_by_parent) for point_id in ids}
        if len(self.index_by_id) != len(payloads):
            raise ValueError("Qdrant indexing requires unique chunk IDs")
        self._check_point_ids()
        version = fingerprint(["v2", self.embedding_fingerprint, texts, payloads])[:24]
        self.collection = f"{QDRANT_COLLECTION}_{version}"
        with startup_stage("qdrant_collection_lookup"):
            exists = with_retries(self.client.collection_exists, self.collection)
        expected_keys = {}
        for payload, text in zip(payloads, texts, strict=True):
            key = fingerprint([self.embedding_fingerprint, text])
            payload.update(embedding_key=key, embedding_fingerprint=self.embedding_fingerprint,
                           embedding_model=self.collection_metadata["embedding_configuration"]["model_repository"])
            expected_keys[payload["chunk_id"]] = key
        with startup_stage("qdrant_collection_validation", existing=exists):
            present = self._validate_collection(expected_keys) if exists else set()
        active = aliases(self.client).get(ACTIVE) if self.on_server else None
        if present == expected_keys.keys():
            if self.on_server and not self.build and active != self.collection:
                log.warning("Collection %s is complete but not marked as active. Run python -m App.prepare_index.",
                            self.collection, extra={"event": "vector_index_not_active"})
            log.info("Reusing complete Qdrant collection %s (%d vector points)", self.collection, len(payloads),
                     extra={"event": "vector_index_reused", "collection_name": self.collection,
                            "embedding_fingerprint": self.embedding_fingerprint, "point_count": len(payloads)})
            return
        changed = self._report_changes(active) if active else {}
        if not self.build:
            texts_by_id = {payload["chunk_id"]: text for payload, text in zip(payloads, texts, strict=True)}
            if active and not self.exact_only and self._can_serve(active, changed, texts_by_id):
                log.error("Serving from %s until python -m App.prepare_index has built %s", active, self.collection,
                          extra={"event": "vector_index_outdated", "collection_name": active})
                self.collection = active
                return
            raise IndexNotReady(
                f"Prepared Qdrant index is incomplete: {len(present)}/{len(expected_keys)} validated points in "
                f"{self.collection}. Run python -m App.prepare_index with this application version, then start the API."
            )

        pending = [(payload, text) for payload, text in zip(payloads, texts, strict=True)
                   if payload["chunk_id"] not in present]
        text_by_key = {payload["embedding_key"]: text for payload, text in pending}

        with startup_stage("qdrant_embedding_reuse", requested=len(text_by_key)):
            vectors = self._reuse_embeddings(set(text_by_key), exists)
        reused = len(vectors)
        missing = [key for key in text_by_key if key not in vectors]
        uploaded = self._upload(pending, vectors)
        for start in range(0, len(missing), ENCODE_BATCH_SIZE):
            keys = missing[start:start + ENCODE_BATCH_SIZE]
            with startup_stage("embedding_generation", inputs=len(keys), completed=start, total=len(missing)):
                encoded = self._encode(embed, [text_by_key[key] for key in keys])
            vectors.update(zip(keys, encoded, strict=True))
            uploaded += self._upload(pending[uploaded:], vectors)
            log.info("Indexed %d of %d new passages", start + len(keys), len(missing), extra={"event": "vector_index_progress"})
        with startup_stage("qdrant_final_validation", points=len(expected_keys)):
            if self._validate_collection(expected_keys) != expected_keys.keys():
                raise RuntimeError(f"Incomplete vector index {self.collection}")
        log.info("Indexed Qdrant collection %s: %d uploaded, %d present, %d distinct embeddings reused, %d encoded",
                 self.collection, len(pending), len(present), reused, len(missing),
                 extra={"event": "vector_index_validated", "collection_name": self.collection,
                        "embedding_fingerprint": self.embedding_fingerprint, "point_count": len(payloads),
                        "uploaded_points": len(pending), "resumed_points": len(present),
                        "reused_vectors": reused, "encoded_vectors": len(missing)})

    def _report_changes(self, active: str) -> dict[str, tuple]:
        """Log how the configuration behind the active collection differs from the current one."""
        metadata = with_retries(self.client.get_collection, active).config.metadata or {}
        # Stored values went through JSON, which turns tuples into lists.
        stored, current = (json.loads(json.dumps(settings)) for settings in (
            metadata.get("embedding_configuration") or {}, self.collection_metadata["embedding_configuration"]))
        changed = differences(stored, current)
        details = "; ".join(f"{name}: stored {old!r}, current {new!r}" for name, (old, new) in changed.items())
        log.log(logging.WARNING if self.build else logging.ERROR,
                "The active index %s does not match this application version. %s", active,
                f"Changed embedding settings: {details}" if changed else "The documents or their metadata have changed.",
                extra={"event": "vector_index_mismatch", "collection_name": active, "changed_settings": sorted(changed)})
        return changed

    def _can_serve(self, active: str, changed: dict[str, tuple], texts_by_id: dict[str, str]) -> bool:
        """Whether the vectors are still right: same model, same texts, and only the library versions differ."""
        if any(not name.startswith("encoding.libraries.") for name in changed):
            return False
        config = with_retries(self.client.get_collection, active).config
        stored = (config.metadata or {}).get("embedding_fingerprint")
        if not stored or config.params.vectors != models.VectorParams(size=self.dimensions, distance=models.Distance.DOT):
            return False
        keys = {record.id: (record.payload or {}).get("embedding_key") for record in self._records(active, ["embedding_key"])}
        return keys == {point_id: fingerprint([stored, text]) for point_id, text in texts_by_id.items()}

    def _check_point_ids(self) -> None:
        """Reject IDs that Qdrant refuses or rewrites before any text is encoded."""
        for point_id in self.index_by_id:
            try:
                canonical = str(UUID(point_id))
            except (ValueError, AttributeError, TypeError):
                canonical = None
            if canonical != point_id:
                raise ValueError(f"Qdrant indexing requires lowercase UUID chunk IDs: {point_id!r}")

    def _encode(self, embed, texts: list[str]) -> np.ndarray:
        encoded = np.asarray(embed(texts, kind="passage"))
        if encoded.shape != (len(texts), self.dimensions) or not np.isfinite(encoded).all():
            raise ValueError("Passage encoder returned invalid vectors")
        if not np.allclose(np.linalg.norm(encoded, axis=1), 1.0, atol=0.01):
            raise ValueError("Passage encoder returned vectors that are not normalized, so scores would not be cosine similarity")
        return encoded

    def _upload(self, pending: list[tuple[dict, str]], vectors: dict[str, np.ndarray]) -> int:
        """Upload passages up to the first one without a vector. Document order keeps the order of equal scores stable."""
        points = [payload for payload, _ in takewhile(lambda item: item[0]["embedding_key"] in vectors, pending)]
        if not points:
            return 0
        with startup_stage("qdrant_population", points=len(points)):
            self._ensure_collection()
            for start in range(0, len(points), BATCH_SIZE):
                with_retries(self.client.upsert, self.collection, [
                    models.PointStruct(id=payload["chunk_id"], vector=vectors[payload["embedding_key"]].tolist(),
                                       payload=payload)
                    for payload in points[start:start + BATCH_SIZE]
                ], wait=True)
        return len(points)

    def _ensure_collection(self) -> None:
        if with_retries(self.client.collection_exists, self.collection):
            return
        try:
            # The encoder L2-normalizes embeddings, so dot product is cosine similarity.
            with_retries(self.client.create_collection, self.collection, vectors_config=models.VectorParams(
                size=self.dimensions, distance=models.Distance.DOT,
            ), metadata=self.collection_metadata)
        except UnexpectedResponse:
            # Another process may have created it, or a timed-out attempt may have succeeded.
            if (not with_retries(self.client.collection_exists, self.collection)
                    or not self._compatible(self.collection)):
                raise

    def _records(self, collection, fields, *, scroll_filter=None):
        offset = None
        while True:
            records, offset = with_retries(self.client.scroll, collection, limit=BATCH_SIZE, offset=offset,
                                           with_payload=fields, scroll_filter=scroll_filter)
            yield from records
            if offset is None:
                break

    def _compatible(self, collection: str) -> bool:
        config = with_retries(self.client.get_collection, collection).config
        vectors = config.params.vectors
        metadata = config.metadata or {}
        return (isinstance(vectors, models.VectorParams) and vectors.size == self.dimensions
                and vectors.distance == models.Distance.DOT
                # The fingerprint covers the whole configuration. The stored copy may differ in JSON types.
                and metadata.get("embedding_fingerprint") == self.embedding_fingerprint)

    def _validate_collection(self, expected_keys: dict[str, str]) -> set[str]:
        if not self._compatible(self.collection):
            raise RuntimeError(f"Incompatible configuration for vector index {self.collection}")
        present = set()
        for record in self._records(self.collection, ["embedding_key", "embedding_fingerprint"]):
            payload = record.payload or {}
            point_id = str(record.id)
            if (point_id not in expected_keys or payload.get("embedding_key") != expected_keys[point_id]
                    or payload.get("embedding_fingerprint") != self.embedding_fingerprint):
                raise RuntimeError(f"Incompatible point in vector index {self.collection}: {record.id}")
            present.add(point_id)
        return present

    def _reuse_embeddings(self, wanted: set[str], current_exists: bool) -> dict[str, np.ndarray]:
        collections = [self.collection] if current_exists else []
        pattern = re.compile(re.escape(QDRANT_COLLECTION) + r"_[0-9a-f]{24}")
        collections.extend(item.name for item in with_retries(self.client.get_collections).collections
                           if item.name != self.collection and pattern.fullmatch(item.name))
        model_filter = models.Filter(must=[models.FieldCondition(
            key="embedding_fingerprint", match=models.MatchValue(value=self.embedding_fingerprint),
        )])
        vectors = {}
        for collection in collections:
            if not self._compatible(collection):
                continue
            matching = {}
            for record in self._records(collection, ["embedding_key"], scroll_filter=model_filter):
                key = (record.payload or {}).get("embedding_key")
                if key in wanted:
                    matching.setdefault(key, record.id)
                if len(matching) == len(wanted):
                    break
            ids = list(matching.values())
            keys_by_id = {point_id: key for key, point_id in matching.items()}
            for start in range(0, len(ids), BATCH_SIZE):
                records = with_retries(self.client.retrieve, collection, ids[start:start + BATCH_SIZE],
                                       with_payload=False, with_vectors=True)
                for record in records:
                    if (isinstance(record.vector, list) and len(record.vector) == self.dimensions
                            and np.isfinite(record.vector).all()):
                        key = keys_by_id[record.id]
                        vectors[key] = np.asarray(record.vector, dtype="float32")
                        wanted.discard(key)
            if not wanted:
                break
        return vectors

    def search(self, vector: list[float], eligible: list[int], limit: int, *, exact: bool = False,
               score_threshold: float | None = None):
        if not eligible or limit < 1:
            return []
        query_filter = None
        point_count = len(self.index_by_id)
        if len(eligible) < len(self.point_ids):
            ids = [point_id for index in eligible for point_id in self.ids_by_parent[index]]
            point_count = len(ids)
            query_filter = models.Filter(must=[models.HasIdCondition(has_id=ids)])
        # Extra child matches must not crowd distinct parents out of the requested rank.
        point_limit = min(point_count, limit + point_count - len(eligible))
        points = with_retries(
            self.client.query_points, self.collection, query=vector, query_filter=query_filter, limit=point_limit,
            search_params=models.SearchParams(exact=exact), with_payload=False, score_threshold=score_threshold,
            timeout=SEARCH_TIMEOUT_SECONDS, delays=SEARCH_RETRY_DELAYS, retry_timeouts=False,
        ).points
        best = {}
        for point in points:
            index = self.index_by_id.get(str(point.id))
            if index is None:
                log.warning("Ignoring a point that is not part of this index: %s", point.id,
                            extra={"event": "unknown_vector_point"})
                continue
            best[index] = max(best.get(index, float("-inf")), point.score)
        return sorted(best.items(), key=lambda item: (-item[1], item[0]))[:limit]

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.local_folder:
            local_clients.release(self.local_folder)
        else:
            self.client.close()
