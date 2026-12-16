"""Optional timing of the startup stages."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from time import perf_counter


log = logging.getLogger(__name__)


@contextmanager
def startup_stage(stage, **counts):
    if os.getenv("RAG_STARTUP_DIAGNOSTICS") != "1":
        yield
        return
    started = perf_counter()
    details = {"stage": stage, **counts}

    def emit(status, **values):
        log.info("rag_startup %s", json.dumps({**details, "status": status,
                                             "timestamp": datetime.now(timezone.utc).isoformat(), **values}))

    emit("started")
    try:
        yield
    except Exception as exc:
        emit("failed", error_type=type(exc).__name__, elapsed_ms=round((perf_counter() - started) * 1000, 2))
        raise
    else:
        emit("completed", elapsed_ms=round((perf_counter() - started) * 1000, 2))
