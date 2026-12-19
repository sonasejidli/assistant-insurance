"""Log lines as JSON, each with the id that connects everything done for one claim."""

from contextvars import ContextVar
import logging
from typing import Any

from App.shared.infrastructure import telemetry


# Set while an event is handled. Log lines written meanwhile, by any part of the application, carry it.
correlation: ContextVar[str | None] = ContextVar("correlation_id", default=None)


class JsonFormatter(telemetry.JsonFormatter):
    """One JSON object per line. An error is named by its type, because its text can quote a claim or an address."""

    def fields(self, record: logging.LogRecord) -> dict[str, Any]:
        return {**super().fields(record), "correlation_id": correlation.get()}


def configure() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # The client logs every frame problem with addresses, and the application reports what matters itself.
    logging.getLogger("pika").setLevel(logging.ERROR)
