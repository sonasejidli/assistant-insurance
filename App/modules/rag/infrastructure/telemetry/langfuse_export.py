"""Optional export of request traces to Langfuse."""

import logging

from App.modules.rag.infrastructure.config.settings import langfuse_enabled, langfuse_endpoint
from App.shared.infrastructure import llm_tracing


log = logging.getLogger(__name__)


def export_trace(trace):
    if not langfuse_enabled():
        return
    endpoint = langfuse_endpoint()
    if endpoint and not endpoint.startswith("https://"):
        log.warning("Telemetry export disabled for a non-HTTPS endpoint")
        return
    try:
        # The stages hold timings, scores, ids and outcomes, and no text of a question or an answer.
        llm_tracing.record(trace["route"], {key: value for key, value in trace.items() if key != "stages"},
                           [(row["stage"], {key: value for key, value in row.items() if key != "stage"})
                            for row in trace["stages"]])
    except Exception as exc:
        log.warning("Telemetry export failed (%s)", type(exc).__name__)
