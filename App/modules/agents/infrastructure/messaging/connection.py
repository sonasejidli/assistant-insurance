"""Connections to RabbitMQ, and publishing that waits for the broker to confirm."""

from collections.abc import Callable
import logging
from threading import Event, Lock
from typing import Any

import pika
from pika.adapters.thread_safe_connection import Channel

from App.modules.agents.application.ports import PublishFailed


log = logging.getLogger(__name__)
TIMEOUT_SECONDS = 10
HEARTBEAT_SECONDS = 30


def connect(url: str, on_close: Callable[..., None] | None = None) -> pika.Connection:
    """Open a connection whose I/O runs in its own thread, so that long work never delays the heartbeats.

    The address holds the password. Callers log the type of an error and never its text.
    """
    parameters = pika.URLParameters(url)
    parameters.heartbeat = HEARTBEAT_SECONDS
    parameters.socket_timeout = TIMEOUT_SECONDS
    # A broker that is short of memory or disk stops taking messages. Waiting for it has to end.
    parameters.blocked_connection_timeout = 3 * TIMEOUT_SECONDS
    return pika.Connection(parameters, on_close_callback=on_close, timeout=TIMEOUT_SECONDS)


def close(connection: pika.Connection | None) -> None:
    if connection is not None:
        try:
            connection.close(timeout=TIMEOUT_SECONDS)
        except Exception as exc:
            log.debug("Closing the broker connection failed (%s)", type(exc).__name__)


class Confirmed:
    """A channel on which publish returns only after the broker has stored the message in a queue."""

    def __init__(self, connection: pika.Connection):
        self.channel: Channel = connection.channel(timeout=TIMEOUT_SECONDS)
        self.lock = Lock()
        self.answered = Event()
        self.outcome = ""
        self.returned = False
        self.broken = False
        self.channel.confirm_delivery(self._confirmed, timeout=TIMEOUT_SECONDS)
        self.channel.add_on_return_callback(self._returned)

    def publish(self, exchange: str, routing_key: str, body: bytes, properties: pika.BasicProperties, *,
                mandatory: bool = True) -> None:
        """Raise PublishFailed unless the broker confirms. mandatory also fails a message that no queue takes."""
        # One message at a time, so every answer of the broker belongs to the message that waits for it.
        with self.lock:
            if self.broken:
                raise PublishFailed("ChannelBroken")
            self.answered.clear()
            self.outcome, self.returned = "", False
            try:
                self.channel.basic_publish(exchange, routing_key, body, properties, mandatory=mandatory)
            except Exception as exc:
                self.broken = True
                raise PublishFailed(type(exc).__name__) from None
            if not self.answered.wait(TIMEOUT_SECONDS):
                # A late answer would be taken for the answer to the next message.
                self.broken = True
                raise PublishFailed("ConfirmTimeout")
            if self.outcome != "Ack":
                raise PublishFailed(self.outcome)

    def _returned(self, *_: Any) -> None:
        """The broker sends an unroutable message back, and only then its confirmation."""
        self.returned = True

    def _confirmed(self, frame: Any) -> None:
        self.outcome = "Unroutable" if self.returned else type(frame.method).__name__
        self.answered.set()
