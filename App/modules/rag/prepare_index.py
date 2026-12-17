"""Prepare the vector index for this application version, or clean up old ones.

    python -m App.prepare_index                     build the index, check it and make it active
    python -m App.prepare_index --manifest          check an existing index and print its manifest
    python -m App.prepare_index --cleanup           list the collections on the server
    python -m App.prepare_index --cleanup --delete  delete those listed as old

The running API keeps answering from its own collection while a new one is built. Restart it on the new version afterwards.
"""

import argparse
import json
import logging
import os
from pathlib import Path

from App.modules.rag.infrastructure.config.settings import QDRANT_PATH, prepared_index_required


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", action="store_true", help="validate an existing index and print its manifest")
    parser.add_argument("--cleanup", action="store_true", help="list collections without loading the model")
    parser.add_argument("--delete", action="store_true", help="with --cleanup, delete the old collections")
    args = parser.parse_args()
    if (args.delete and not args.cleanup) or (args.manifest and args.cleanup):
        parser.error("Use --delete only with --cleanup, and --manifest on its own")
    from App.modules.rag.infrastructure.retrieval.qdrant_index import qdrant_mode

    logging.basicConfig(level=logging.INFO)
    try:
        mode = qdrant_mode()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if mode == "memory" or (mode == "local" and not Path(QDRANT_PATH).is_absolute()):
        raise SystemExit("Set QDRANT_URL, or an absolute local QDRANT_PATH.")
    if args.cleanup:
        if mode != "server":
            raise SystemExit("--cleanup needs QDRANT_URL.")
        cleanup(args.delete)
    else:
        prepare(mode, args.manifest)


def prepare(mode: str, manifest: bool):
    if manifest:
        os.environ["RAG_REQUIRE_PREPARED_INDEX"] = "1"
    elif prepared_index_required():
        raise SystemExit("Unset RAG_REQUIRE_PREPARED_INDEX during index preparation.")
    from App.modules.rag.application.use_cases.prepare_index import index_manifest
    from App.modules.rag.infrastructure.config import catalogs
    from App.modules.rag.infrastructure.retrieval import qdrant_collections
    from App.modules.rag.infrastructure.retrieval.text_retriever import TextRetriever
    from App.modules.rag.infrastructure.telemetry.startup import startup_stage

    with startup_stage("prepare_index"):
        retriever = TextRetriever(terminology=catalogs.terminology(), build_index=not manifest)
        try:
            if manifest:
                print(json.dumps(index_manifest(retriever), sort_keys=True))
            elif mode == "server":
                index = retriever.vector_index
                qdrant_collections.activate(index.client, index.collection)
                show(qdrant_collections.overview(index.client))
        finally:
            retriever.close()


def cleanup(delete: bool):
    from App.modules.rag.infrastructure.retrieval import qdrant_collections
    from App.modules.rag.infrastructure.retrieval.qdrant_index import connect

    client = connect("server")
    try:
        show(qdrant_collections.overview(client))
        if delete:
            print(f"Deleted: {', '.join(qdrant_collections.delete_old(client)) or 'nothing'}")
    finally:
        client.close()


def show(collections: list[dict]):
    for item in collections:
        print(f"{item['role']:<9} {item['points']:>7} points  {item['name']}")
