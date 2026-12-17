"""Stage events and timings of the current request."""

from collections.abc import Callable
from contextvars import ContextVar
from functools import wraps
import json
import logging
from time import perf_counter
from typing import Any
from uuid import uuid4

from App.modules.rag.application.capture import current, record
from App.modules.rag.application.options import AnswerOptions
from App.modules.rag.application.ports import TraceExporter


log = logging.getLogger(__name__)
request_trace: ContextVar[dict[str, Any] | None] = ContextVar("request_trace", default=None)
retrieval_trace: ContextVar[dict[tuple, list[dict]] | None] = ContextVar("retrieval_trace", default=None)


def event(stage, **fields):
    if (capture := current.get()) is not None and stage != "retrieval_results":
        capture["stages"].append({"stage": stage, **fields})
    trace = request_trace.get()
    if trace is not None and len(trace["stages"]) < 160:
        trace["stages"].append({"stage": stage, **fields})


def stage_timing(name, *, capture_only=False):
    def decorate(function):
        @wraps(function)
        def timed(*args, **kwargs):
            if capture_only and current.get() is None:
                return function(*args, **kwargs)
            start = perf_counter()
            failure = {}
            try:
                return function(*args, **kwargs)
            except Exception as exc:
                if (capture := current.get()) is not None:
                    failure["error_type"] = type(exc).__name__
                    attempts = capture["generation_attempts"]
                    if name in {"legacy_model_call", "legal_model_call"} and attempts and attempts[-1]["status"] == "started":
                        attempts[-1].update(status="failed", **failure)
                raise
            finally:
                event(name, latency_ms=round((perf_counter() - start) * 1000, 2), **failure)
        return timed
    return decorate


class RequestTracer:
    """Run one use case inside a request trace."""

    def __init__(self, options: AnswerOptions, export: TraceExporter, describe_error: Callable[[Exception], tuple[str, int]]):
        self.options = options
        self.export = export
        self.describe_error = describe_error

    def run(self, route: str, function: Callable[[], dict], *, client_request_id: str | None = None) -> dict:
        scored = self.options.legal_evidence or self.options.structured_answers
        token = retrieval_trace.set({} if scored else None)
        trace: dict[str, Any] = {"request_id": uuid4().hex, "route": route, "stages": []}
        if client_request_id:
            trace["client_request_id"] = client_request_id
            record(client_request_id=client_request_id)
        trace_token = request_trace.set(trace)
        record(trace_id=trace["request_id"])
        start = perf_counter()
        try:
            result = function()
            if current.get() is not None:
                record(answer=result.get("answer"), citation_ids=[item["id"] for item in result.get("sources", [])],
                       status="returned", response_intent=result.get("intent"), delivery_status=result.get("delivery_status"))
            trace.update(outcome=result.get("delivery_status") or result.get("evidence_status") or result.get("intent") or "returned",
                         empty_retrieval=result.get("hits") == [], answer_chars=len(result.get("answer", "")),
                         cited_sources=len(result.get("sources", [])))
            return result
        except Exception as exc:
            error_type, status_code = self.describe_error(exc)
            record(status="failed", error_type=error_type, status_code=status_code)
            trace.update(outcome="request_failure", status_code=status_code)
            raise
        finally:
            trace["total_ms"] = round((perf_counter() - start) * 1000, 2)
            record(latency_ms=trace["total_ms"])
            if self.options.metrics_log_enabled():
                log.info("rag_request %s", json.dumps(trace, ensure_ascii=False))
            if current.get() is None:
                self.export(trace)
            request_trace.reset(trace_token)
            retrieval_trace.reset(token)
