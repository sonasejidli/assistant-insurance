"""Trace metadata for LangChain calls and token counts from their responses."""

from collections.abc import Mapping

from langchain_core.runnables import RunnableConfig

from App.modules.rag.application.tracing import request_trace


def tracing_config() -> RunnableConfig:
    trace = request_trace.get()
    return {"metadata": {"request_id": trace["request_id"]}} if trace else {}


def model_usage(response):
    usage = getattr(response, "usage_metadata", None) or {}
    if not isinstance(usage, Mapping):
        return {}
    counts = {key: value for key, value in usage.items()
              if key in {"input_tokens", "output_tokens", "total_tokens"} and isinstance(value, int)}
    details = usage.get("output_token_details")
    if isinstance(details, Mapping) and type(details.get("reasoning")) is int:
        counts["reasoning_tokens"] = details["reasoning"]
    return counts
