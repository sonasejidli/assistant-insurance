"""Log lines as JSON, each with the id that connects everything done for one claim."""

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging


# Set while an event is handled. Log lines written meanwhile, by any part of the application, carry it.
correlation: ContextVar[str | None] = ContextVar("correlation_id", default=None)


class JsonFormatter(logging.Formatter):
    """One JSON object per line. An error is named by its type, because its text can quote a claim or an address."""

    def format(self, record: logging.LogRecord) -> str:
        line = {"time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname, "logger": record.name, "message": record.getMessage(),
                "correlation_id": correlation.get()}
        if record.exc_info and record.exc_info[0]:
            line["error"] = record.exc_info[0].__name__
        return json.dumps(line, ensure_ascii=False)


def configure() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # The client logs every frame problem with addresses, and the application reports what matters itself.
    logging.getLogger("pika").setLevel(logging.ERROR)
