"""Numbers that show whether events flow: what waits, what is tried again, what was given up."""

from collections.abc import Callable
import json
import logging
from time import monotonic
from typing import Any

from App.modules.agents.application.ports import Outbox


log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, outbox: Outbox, depths: Callable[[], dict[str, dict[str, int]]], interval: Callable[[], float]):
        self.outbox = outbox
        self.depths = depths
        self.interval = interval
        self.reported = monotonic()

    def status(self) -> dict[str, Any]:
        """Counts only. Nothing in it identifies a claim or a person."""
        waiting, lag = self.outbox.waiting()
        queues = self.depths()
        return {"outbox_waiting": waiting, "outbox_lag_seconds": round(lag, 1),
                "queue_depth": sum(queue["ready"] for queue in queues.values()),
                "retry_count": sum(queue["retrying"] for queue in queues.values()),
                "dlq_size": sum(queue["dead"] for queue in queues.values()), "queues": queues}

    def report(self) -> None:
        """Write the numbers to the log once per interval. A failure to read them never stops the caller."""
        if monotonic() - self.reported < self.interval():
            return
        self.reported = monotonic()
        try:
            log.info("event_metrics %s", json.dumps(self.status()))
        except Exception as exc:
            log.warning("The event metrics could not be read (%s)", type(exc).__name__)
