"""Optional export of request traces to Langfuse."""

import logging
import os


log = logging.getLogger(__name__)


def export_trace(trace):
    if not (os.getenv("LANGFUSE_TRACING_ENABLED", "").lower() in {"1", "true", "yes"}
            and os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return
    endpoint = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
    if endpoint and not endpoint.startswith("https://"):
        log.warning("Telemetry export disabled for a non-HTTPS endpoint")
        return
    try:
        from langfuse import get_client

        client = get_client()
        root = client.start_observation(name=trace["route"], metadata={
            key: value for key, value in trace.items() if key != "stages"
        })
        try:
            for row in trace["stages"]:
                span = root.start_observation(name=row["stage"], metadata={key: value for key, value in row.items() if key != "stage"})
                span.end()
        finally:
            root.end()
    except Exception as exc:
        log.warning("Telemetry export failed (%s)", type(exc).__name__)
