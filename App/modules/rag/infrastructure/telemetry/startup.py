"""Optional timing of the startup stages."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from time import perf_counter

from App.modules.rag.infrastructure.config.settings import startup_diagnostics


log = logging.getLogger(__name__)


@contextmanager
def startup_stage(stage, **counts):
    if not startup_diagnostics():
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
