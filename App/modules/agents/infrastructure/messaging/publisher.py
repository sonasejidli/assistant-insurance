"""RabbitMQ implementation of the event publisher port."""

from collections.abc import Callable
import logging

import pika

from App.modules.agents.application.ports import PublishFailed
from App.modules.agents.domain.events import Envelope
from App.modules.agents.domain.retry import RetryPolicy
from App.modules.agents.infrastructure.messaging.connection import TIMEOUT_SECONDS, Confirmed, close, connect
from App.modules.agents.infrastructure.messaging.messages import encode
from App.modules.agents.infrastructure.messaging.topology import EVENTS, QUEUES, declare
from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
# An event of these types has to reach its queue. The others have no reader yet, and the broker may drop them.
CONSUMED = frozenset(queue.event for queue in QUEUES)
PUBLISHED = telemetry.counter("claims.events.published", "Events handed to the broker, by type and outcome")


class RabbitPublisher:
    """Keeps one connection and opens it again after a failure."""

    def __init__(self, url: Callable[[], str], policy: Callable[[], RetryPolicy]):
        self.url = url
        self.policy = policy
        self.connection: pika.Connection | None = None
        self.channel: Confirmed | None = None

    def publish(self, event: Envelope, *, trace: str | None = None) -> None:
        attributes = {"messaging.system": "rabbitmq", "messaging.destination.name": EVENTS, "event.type": event.type,
                      "event.id": event.event_id, "correlation_id": event.correlation_id}
        outcome = "failed"
        try:
            # Continues the trace of the request or the work that wrote the event. Without one a new trace starts here.
            with telemetry.span(f"publish {event.type}", kind="producer", parent=trace, root=True, attributes=attributes):
                try:
                    channel = self._open()
                    body, properties = encode(event, telemetry.current_trace())
                    channel.publish(EVENTS, event.type, body, properties, mandatory=event.type in CONSUMED)
                except PublishFailed:
                    self.close()
                    raise
                except Exception as exc:
                    self.close()
                    raise PublishFailed(type(exc).__name__) from None
            outcome = "ok"
        finally:
            PUBLISHED.add(1, {"event.type": event.type, "outcome": outcome})

    def _open(self) -> Confirmed:
        if self.channel is None:
            self.connection = connect(self.url(), on_close=self._lost)
            declare(self.connection.channel(timeout=TIMEOUT_SECONDS), len(self.policy().delays))
            self.channel = Confirmed(self.connection)
            log.info("The relay is connected to the broker")
        return self.channel

    def _lost(self, *_) -> None:
        """Runs in the thread of the connection, so it only marks the channel. The next publish opens a new one."""
        if self.channel is not None:
            self.channel.broken = True

    def connected(self) -> bool:
        return self.channel is not None and not self.channel.broken

    def close(self) -> None:
        connection, self.connection, self.channel = self.connection, None, None
        close(connection)
