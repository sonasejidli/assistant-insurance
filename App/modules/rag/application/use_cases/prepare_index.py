"""Describe a prepared index so that a deployment can verify it."""

import hashlib
import json

from App.modules.rag.application.ports import PreparedRetriever
from App.modules.rag.domain.fingerprint import fingerprint


def index_manifest(retriever: PreparedRetriever) -> dict:
    index = retriever.vector_index
    manifest = {
        "schema_version": 1, "collection": index.collection, "validated_points": len(index.index_by_id),
        "embedding_fingerprint": index.embedding_fingerprint,
        "corpus_sha256": fingerprint(retriever.documents),
        "point_ids_sha256": fingerprint(sorted(index.index_by_id)),
    }
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(encoded).hexdigest()
    return manifest
