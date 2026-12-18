"""OpenTelemetry for one process: traces, metrics and logs that can be found by the id of their trace.

Nothing is sent unless OTEL_EXPORTER_OTLP_ENDPOINT names a collector. Without it the functions here do next to nothing
and the application runs as before.

Spans, metrics and log records carry names of routes, queues, tools and models, ids of analyses and events, counts and
durations. They never carry a question, a claim, an answer, the address of a server or the text of an error. That is
why nothing here records an exception itself: only its type is kept.
"""

from collections.abc import Awaitable, Callable, Iterator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
import os
import socket
from time import perf_counter
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.context import Context
from opentelemetry.logs import LogRecord, SeverityNumber, get_logger, set_logger_provider
from opentelemetry.trace import SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


NAME = "insurance-assistant"
# The header and the column that carry a trace from one process to the next, in the W3C form.
TRACEPARENT = "traceparent"
KINDS = {"internal": SpanKind.INTERNAL, "server": SpanKind.SERVER, "client": SpanKind.CLIENT,
         "producer": SpanKind.PRODUCER, "consumer": SpanKind.CONSUMER}
# For durations in seconds, from a cache lookup to an analysis by several agents.
SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)
# Asked every few seconds by the load balancer and the orchestrator. They would bury the requests of people.
PROBES = frozenset({"/livez", "/readyz", "/health"})
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
SEVERITY = ((logging.CRITICAL, SeverityNumber.FATAL), (logging.ERROR, SeverityNumber.ERROR), (logging.WARNING, SeverityNumber.WARN),
            (logging.INFO, SeverityNumber.INFO), (0, SeverityNumber.DEBUG))
Value = str | bool | int | float
# FastAPI brings telemetry of its own, which starts as soon as a process sends anything. It records the address that
# was asked with its query, and for a request that fails validation the values that were sent, such as the text of a
# claim. It is switched off with this setting, and TraceRequests below reports the little that is needed.
FRAMEWORK = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False}

# One line per answered request, in place of the server's own, which writes the address with its query string.
access = logging.getLogger("App.access")
tracer = trace.get_tracer(NAME)
meter = metrics.get_meter(NAME)
propagator = TraceContextTextMapPropagator()
configured = False


def enabled() -> bool:
    return bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()) and os.getenv("OTEL_SDK_DISABLED", "").casefold() != "true"


def configure(service: str) -> bool:
    """Start sending from this process, once. Returns False and changes nothing when no collector is configured.

    The address, the share of traces that is kept and the interval of the metrics come from the standard OTEL_
    variables. A collector that is away costs nothing but its data: sending happens in the background and never raises.
    """
    global configured
    if configured or not enabled():
        return False
    # Loaded only when used, so a process without a collector never loads the exporters.
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create({
        "service.name": os.getenv("OTEL_SERVICE_NAME") or f"{NAME}-{service}", "service.namespace": NAME,
        "service.version": os.getenv("APP_REVISION") or "dev", "service.instance.id": socket.gethostname()})
    traces = TracerProvider(resource=resource)
    traces.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(traces)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())]))
    if os.getenv("OTEL_LOGS_EXPORTER", "").strip().casefold() == "otlp":
        records = LoggerProvider(resource=resource)
        records.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
        set_logger_provider(records)
        logging.getLogger().addHandler(ExportedLogs())
    # While the collector is away the exporters report every attempt. Only what they finally gave up is logged.
    logging.getLogger("opentelemetry").setLevel(logging.ERROR)
    configured = True
    logging.getLogger(__name__).info("Telemetry is sent for %s", resource.attributes["service.name"])
    return True


def clean(attributes: Mapping[str, Any] | None) -> dict[str, Value]:
    """Attributes with a value. None is left out, because a span accepts no empty value."""
    return {name: value for name, value in (attributes or {}).items() if isinstance(value, (str, bool, int, float))}


def extract(parent: str | bytes | Mapping[Any, Any] | None) -> Context:
    """The trace that a header or a stored value continues. Anything else starts a new trace."""
    value = parent.get(TRACEPARENT) if isinstance(parent, Mapping) else parent
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    return propagator.extract({TRACEPARENT: value}, context=Context()) if isinstance(value, str) else Context()


def current_trace() -> str | None:
    """The running span in the form that extract() reads, to hand the trace to another process. None outside a trace."""
    carrier: dict[str, str] = {}
    propagator.inject(carrier)
    return carrier.get(TRACEPARENT)


def trace_ids() -> tuple[str, str] | None:
    """The ids of the running trace and span as they appear in a trace viewer."""
    context = trace.get_current_span().get_span_context()
    return (format(context.trace_id, "032x"), format(context.span_id, "016x")) if context.is_valid else None


@contextmanager
def span(name: str, *, kind: str = "internal", parent: str | bytes | Mapping[Any, Any] | None = None, root: bool = False,
         attributes: Mapping[str, Any] | None = None) -> Iterator[trace.Span]:
    """A span around the block. With parent or root it does not continue the running trace but the given one, or none.

    An exception marks the span as failed with the type of the exception. Its text and its traceback are not kept.
    """
    context = extract(parent) if root or parent is not None else None
    with tracer.start_as_current_span(name, context=context, kind=KINDS[kind], attributes=clean(attributes),
                                      record_exception=False, set_status_on_exception=False) as current:
        try:
            yield current
        except Exception as exc:
            fail(current, type(exc).__name__)
            raise


def fail(current: trace.Span, reason: str) -> None:
    current.set_attribute("error.type", reason)
    current.set_status(Status(StatusCode.ERROR, reason))


def counter(name: str, description: str, unit: str = ""):
    """Without a unit, because a collector that writes for Prometheus derives a part of the name from it."""
    return meter.create_counter(name, unit=unit, description=description)


def histogram(name: str, description: str, unit: str = "s", boundaries: Sequence[float] = SECONDS):
    return meter.create_histogram(name, unit=unit, description=description, explicit_bucket_boundaries_advisory=boundaries)


def gauge(name: str, description: str, unit: str = ""):
    return meter.create_gauge(name, unit=unit, description=description)


REQUESTS = histogram("http.server.request.duration", "Time to answer a request, by route and status")
MODEL_CALLS = counter("llm.requests", "Calls of a language model, by module, model and outcome")
MODEL_SECONDS = histogram("llm.request.duration", "Time a language model took to answer")


@contextmanager
def model_call(module: str, provider: str, model: str) -> Iterator[trace.Span]:
    """A span, a count and a duration for one call of a language model. Neither the prompt nor the reply is kept."""
    attributes = {"module": module, "gen_ai.system": provider, "gen_ai.request.model": model}
    started, outcome = perf_counter(), "error"
    try:
        with span(f"llm {provider}", kind="client", attributes=attributes) as current:
            yield current
        outcome = "ok"
    finally:
        MODEL_CALLS.add(1, {**attributes, "outcome": outcome})
        MODEL_SECONDS.record(perf_counter() - started, attributes)


Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


class TraceRequests:
    """ASGI middleware: a span, a duration and a log line for every request.

    They name the route, never the address that was asked: neither its query string nor the values in its path, and
    not the address of the caller either. The gateway in front keeps the path and the caller, without the query string.
    """

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in PROBES:
            await self.app(scope, receive, send)
            return
        method = scope["method"] if scope["method"] in METHODS else "_OTHER"
        incoming = next((value for name, value in scope.get("headers", ()) if name == b"traceparent"), None)
        status, started = [500], perf_counter()

        async def answer(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status[0] = message["status"]
            await send(message)

        with span(method, kind="server", parent=incoming, root=True) as current:
            try:
                await self.app(scope, receive, answer)
            finally:
                # The route is known only after the request was matched. Its pattern is used, so ids stay out of the names.
                route = getattr(scope.get("route"), "path", None) or "unmatched"
                attributes = {"http.request.method": method, "http.route": route, "http.response.status_code": status[0]}
                current.update_name(f"{method} {route}")
                current.set_attributes(attributes)
                if status[0] >= 500:
                    fail(current, str(status[0]))
                seconds = perf_counter() - started
                REQUESTS.record(seconds, attributes)
                access.info("%s %s %d %.0f ms", method, route, status[0], seconds * 1000)


def traced(app: Any) -> Any:
    """The application with the middleware above."""
    app.add_middleware(TraceRequests)
    return app


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with the ids of the running trace. An error is named by its type only."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(self.fields(record), ensure_ascii=False)

    def fields(self, record: logging.LogRecord) -> dict[str, Any]:
        line: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname, "logger": record.name, "message": record.getMessage()}
        if ids := trace_ids():
            line["trace_id"], line["span_id"] = ids
        if record.exc_info and record.exc_info[0]:
            line["error"] = record.exc_info[0].__name__
        return line


def configure_logging() -> None:
    """Plain lines as before, or JSON lines with trace ids when LOG_FORMAT=json.

    The request log of the server is switched off in both cases: it writes the query string and the address of the
    caller. TraceRequests writes a line for every request instead.
    """
    requests = logging.getLogger("uvicorn.access")
    requests.handlers.clear()
    requests.propagate = False
    if os.getenv("LOG_FORMAT", "").strip().casefold() != "json":
        logging.basicConfig(level=logging.INFO)
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # What the server itself reports, such as a request that ended in an error, takes the same way. Its own handler
    # would print the text of the error, which can hold what a person sent.
    server = logging.getLogger("uvicorn")
    server.handlers.clear()
    server.propagate = True


class ExportedLogs(logging.Handler):
    """Sends the log lines of the application to the collector, each with the trace it was written in."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.logger = get_logger(NAME)

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("opentelemetry"):
            return  # a failure to send must not produce more to send
        try:
            attributes = {"logger": record.name, "event": getattr(record, "event", None),
                          "error.type": record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else None}
            self.logger.emit(LogRecord(
                timestamp=int(record.created * 1e9), severity_text=record.levelname, body=record.getMessage(),
                severity_number=next(number for level, number in SEVERITY if record.levelno >= level),
                attributes=clean(attributes)))
        except Exception:
            self.handleError(record)
