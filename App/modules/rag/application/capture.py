"""Request-local record of how an answer was produced. The release gate and offline evaluations read it."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
from typing import Any


current: ContextVar[dict[str, Any] | None] = ContextVar("evaluation_capture", default=None)
# Set together with `current`, so only code that found a capture may ask for it.
resources: ContextVar[dict[str, Any]] = ContextVar("evaluation_resources")


@contextmanager
def recording(provider_timeout_ms=None, retry_policy=None) -> Iterator[dict[str, Any]]:
    row: dict[str, Any] = {"stages": [], "branches": [], "generation_attempts": []}
    if provider_timeout_ms is not None:
        row["provider_timeout_ms"] = provider_timeout_ms
    if retry_policy is not None:
        row["provider_retry_policy"] = retry_policy
        row["provider_calls"] = []
    with ExitStack() as stack:
        token = current.set(row)
        resource_token = resources.set({"stack": stack, "retry_count": 0, "wait_seconds": 0.0})
        try:
            yield row
        finally:
            resources.reset(resource_token)
            current.reset(token)


def record(**fields):
    if (row := current.get()) is not None:
        row.update(fields)


def decision(mode, reason):
    record(mode=mode, decision_reason=reason)


def model_attempt(model, version, prompt, content, *, provider="openrouter"):
    if (row := current.get()) is None:
        return {}
    evidence, _, _ = content.partition("\n</context>")
    attempt = {
        "status": "started",
        "provider": provider, "model": model, "prompt_version": version,
        "prompt_sha256": sha256(prompt.encode("utf-8")).hexdigest(),
        "evidence_context": evidence.removeprefix("<context>\n"),
        "sources": row.get("packed_sources"),
    }
    row["generation_attempts"].append(attempt)
    return attempt


def model_response(attempt, response):
    if attempt:
        attempt.update(status="returned", output=response.text)
        metadata = getattr(response, "response_metadata", None) or {}
        for source, target in (("model_name", "returned_model"), ("provider", "upstream_provider"),
                               ("finish_reason", "finish_reason")):
            if isinstance(metadata.get(source), str):
                attempt[target] = metadata[source]
