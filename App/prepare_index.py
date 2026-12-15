"""Prepare the packaged corpus in an explicitly selected local Qdrant directory."""

import argparse
import json
import logging
import os
from pathlib import Path

from App.infrastructure.config.settings import QDRANT_PATH, QDRANT_URL


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="store_true", help="Validate an existing index and emit its manifest")
    args = parser.parse_args()
    if QDRANT_URL or not QDRANT_PATH or not Path(QDRANT_PATH).is_absolute():
        raise SystemExit("Set an absolute local QDRANT_PATH and leave QDRANT_URL unset.")
    if args.manifest:
        os.environ["RAG_REQUIRE_PREPARED_INDEX"] = "1"
    elif os.getenv("RAG_REQUIRE_PREPARED_INDEX") == "1":
        raise SystemExit("Unset RAG_REQUIRE_PREPARED_INDEX during index preparation.")
    from App.application.use_cases.prepare_index import index_manifest
    from App.infrastructure.retrieval.text_retriever import TextRetriever
    from App.infrastructure.telemetry.startup import startup_stage

    logging.basicConfig(level=logging.INFO)
    with startup_stage("prepare_index"):
        retriever = TextRetriever()
        try:
            if args.manifest:
                print(json.dumps(index_manifest(retriever), sort_keys=True))
        finally:
            retriever.close()


if __name__ == "__main__":
    main()
