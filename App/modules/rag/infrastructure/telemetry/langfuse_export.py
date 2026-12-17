"""Optional export of request traces to Langfuse."""

import logging

from App.modules.rag.infrastructure.config.settings import langfuse_enabled, langfuse_endpoint


log = logging.getLogger(__name__)


def export_trace(trace):
    if not langfuse_enabled():
        return
    endpoint = langfuse_endpoint()
    if endpoint and not endpoint.startswith("https://"):
        log.warning("Telemetry export disabled for a non-HTTPS endpoint")
        return
    try:
        from langfuse import get_client  # pyright: ignore[reportMissingImports]  (optional on developer machines)

        client = get_client()
        root = client.start_observation(name=trace["route"], metadata={
            key: value for key, value in trace.items() if key != "stages"
        })
        try:
            for row in trace["stages"]:
                span = root.start_observation(as_type="span", name=row["stage"], metadata={
                    key: value for key, value in row.items() if key != "stage"
                })
                span.end()
        finally:
            root.end()
    except Exception as exc:
        log.warning("Telemetry export failed (%s)", type(exc).__name__)
