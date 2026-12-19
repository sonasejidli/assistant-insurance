"""The one Langfuse client of a process, for traces of the work of language models and agents.

Off unless LANGFUSE_TRACING_ENABLED is set together with both keys and the server is reached over HTTPS.

By default only names, durations, token counts and ids are sent: every input and every output is replaced before it
leaves the process. LANGFUSE_CAPTURE_CONTENT=1 sends them with identifiers masked. Names of people cannot be recognized
reliably and stay in the text then, so that switch is a decision about personal data.

The client has a tracer of its own. Its spans therefore never reach the OpenTelemetry collector, and the spans of
requests and databases never reach Langfuse. Both still belong to the same trace, because the running trace is shared.
"""

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
import logging
import os
import re
from threading import Lock
from typing import Any


log = logging.getLogger(__name__)
HIDDEN = "[hidden]"
# Technical entries that tell which step ran with which model. Everything else of a mapping is replaced.
KEPT = frozenset({"analysis_id", "thread_id", "tolerant", "langgraph_node", "langgraph_step", "ls_provider", "ls_model_name",
                  "ls_model_type", "ls_temperature", "ls_max_tokens", "tags"})
HARMLESS = re.compile(r"[\w.:/@ -]{0,80}")
# With content switched on: entries that are about a person are still replaced, whatever they hold.
PERSONAL = re.compile(r"name|mail|phone|mobile|address|birth|passport|iban|card|account|contact|owner|submitted_by|reviewer", re.I)
PATTERNS = (
    ("[EMAIL]", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # Any longer run of digits: phone, card, account, identity and policy numbers. Dates and large amounts go with them.
    ("[NUMBER]", re.compile(r"\+?\d(?:[ ()/.-]?\d){4,}")),
    ("[ID]", re.compile(r"(?<![\w-])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{7,}(?![\w-])")),
)
# Set while this file itself writes a trace whose values the caller built without any content.
plain: ContextVar[bool] = ContextVar("plain_trace", default=False)
lock = Lock()
state: dict[str, Any] = {}


def flag(name: str) -> bool:
    return os.getenv(name, "").strip().casefold() in {"1", "true", "yes"}


def enabled() -> bool:
    if not (flag("LANGFUSE_TRACING_ENABLED") and os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return False
    endpoint = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
    return not endpoint or endpoint.startswith("https://")


def capture_content() -> bool:
    return flag("LANGFUSE_CAPTURE_CONTENT")


def sample_rate() -> float:
    """The share of traces that is sent, from 0 to 1."""
    rate = float(os.getenv("LANGFUSE_SAMPLE_RATE") or 1)
    if not 0 <= rate <= 1:
        raise ValueError("LANGFUSE_SAMPLE_RATE must be between 0 and 1")
    return rate


def harmless(value: Any) -> bool:
    if isinstance(value, (bool, int, float)) or value is None:
        return True
    if isinstance(value, str):
        return HARMLESS.fullmatch(value) is not None
    return isinstance(value, (list, tuple)) and len(value) <= 10 and all(isinstance(item, str) and harmless(item) for item in value)


def names_only(data: Any) -> Any:
    """Without content: the names of the entries stay, and of the values only the technical ones."""
    if isinstance(data, Mapping):
        return {str(key): value if str(key) in KEPT and harmless(value) else HIDDEN for key, value in data.items()}
    return None if data is None else HIDDEN


def masked(data: Any) -> Any:
    """With content: text without the identifiers that can be recognized, and nothing of an entry about a person."""
    if isinstance(data, str):
        for label, pattern in PATTERNS:
            data = pattern.sub(label, data)
        return data
    if isinstance(data, Mapping):
        return {str(key): HIDDEN if PERSONAL.search(str(key)) else masked(value) for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return [masked(item) for item in data]
    return data if isinstance(data, (bool, int, float)) or data is None else HIDDEN


def mask(*, data: Any, **_: Any) -> Any:
    """Called by the client for every input, output and metadata before it is sent. A failure hides the value."""
    if plain.get():
        return data
    try:
        return masked(data) if capture_content() else names_only(data)
    except Exception:
        return HIDDEN


def client() -> Any | None:
    """The client, created at the first use. None while tracing is off."""
    if not enabled():
        return None
    with lock:
        if "client" not in state:
            # Loaded only when used. Developer machines may be without the package.
            from langfuse import Langfuse  # pyright: ignore[reportMissingImports]
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.sampling import TraceIdRatioBased

            rate = sample_rate()
            # The client reads the variable itself and fails on an empty value, which a Compose file easily passes.
            os.environ["LANGFUSE_SAMPLE_RATE"] = str(rate)
            state["provider"] = TracerProvider(sampler=TraceIdRatioBased(rate))
            state["client"] = Langfuse(tracer_provider=state["provider"], mask=mask, release=os.getenv("APP_REVISION") or None)
            log.info("Traces of language-model work are sent to Langfuse, %s content",
                     "with masked" if capture_content() else "without", extra={"event": "llm_tracing_enabled"})
        return state["client"]


def callbacks() -> list[Any]:
    """Callbacks for a LangChain or LangGraph run: one that reports to Langfuse, or none while tracing is off."""
    try:
        if client() is None:
            return []
        from langfuse.langchain import CallbackHandler  # pyright: ignore[reportMissingImports]

        return [CallbackHandler(public_key=os.environ["LANGFUSE_PUBLIC_KEY"])]
    except Exception as exc:
        # Tracing must never stop the work that it describes.
        log.warning("Tracing of language-model work is unavailable (%s)", type(exc).__name__)
        return []


def record(name: str, metadata: Mapping[str, Any], steps: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
    """Write one finished trace with its steps. The caller passes metadata only, so it is sent as it is."""
    current = client()
    if current is None:
        return
    token = plain.set(True)
    try:
        root = current.start_observation(name=name, metadata=dict(metadata))
        try:
            for step, details in steps:
                root.start_observation(as_type="span", name=step, metadata=dict(details)).end()
        finally:
            root.end()
    finally:
        plain.reset(token)


def close() -> None:
    """Send what is waiting and forget the client. For the end of a process and for tests."""
    with lock:
        current = state.pop("client", None)
        state.pop("provider", None)
    if current is not None:
        current.shutdown()
