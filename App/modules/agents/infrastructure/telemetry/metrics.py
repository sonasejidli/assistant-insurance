"""Numbers that show whether events flow: what waits, what is tried again, what was given up."""

from collections.abc import Callable
import json
import logging
from time import monotonic
from typing import Any

from App.modules.agents.application.ports import Outbox
from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
QUEUED = telemetry.gauge("claims.queue.messages", "Events in the queues of a kind of work: ready, retrying or dead")
OUTBOX_WAITING = telemetry.gauge("claims.outbox.waiting", "Events that were saved and are not published yet")
OUTBOX_LAG = telemetry.gauge("claims.outbox.lag", "Age of the oldest event that is not published yet", "s")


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
            status = self.status()
            log.info("event_metrics %s", json.dumps(status))
            OUTBOX_WAITING.set(status["outbox_waiting"])
            OUTBOX_LAG.set(status["outbox_lag_seconds"])
            for queue, counts in status["queues"].items():
                for state, count in counts.items():
                    QUEUED.set(count, {"queue": queue, "state": state})
        except Exception as exc:
            log.warning("The event metrics could not be read (%s)", type(exc).__name__)
