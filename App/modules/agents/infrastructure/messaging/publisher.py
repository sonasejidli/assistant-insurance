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


log = logging.getLogger(__name__)
# An event of these types has to reach its queue. The others have no reader yet, and the broker may drop them.
CONSUMED = frozenset(queue.event for queue in QUEUES)


class RabbitPublisher:
    """Keeps one connection and opens it again after a failure."""

    def __init__(self, url: Callable[[], str], policy: Callable[[], RetryPolicy]):
        self.url = url
        self.policy = policy
        self.connection: pika.Connection | None = None
        self.channel: Confirmed | None = None

    def publish(self, event: Envelope) -> None:
        try:
            channel = self._open()
            body, properties = encode(event)
            channel.publish(EVENTS, event.type, body, properties, mandatory=event.type in CONSUMED)
        except PublishFailed:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise PublishFailed(type(exc).__name__) from None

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
