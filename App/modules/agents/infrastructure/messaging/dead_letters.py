"""Look at the events that were given up, send them again, and count what waits in every queue."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
from typing import Any, cast

import pika
from pika.adapters.thread_safe_connection import Channel

from App.modules.agents.domain.retry import RetryPolicy
from App.modules.agents.infrastructure.messaging import messages
from App.modules.agents.infrastructure.messaging.connection import TIMEOUT_SECONDS, Confirmed, close, connect
from App.modules.agents.infrastructure.messaging.topology import QUEUES, WORK, WorkQueue, declare


def queue_named(name: str) -> WorkQueue:
    """Find a queue by its short name, such as analysis."""
    return next(queue for queue in QUEUES if queue.name.rsplit(".", 1)[-1] == name)


class Broker:
    def __init__(self, url: Callable[[], str], policy: Callable[[], RetryPolicy]):
        self.url = url
        self.policy = policy

    @contextmanager
    def _open(self) -> Iterator[tuple[pika.Connection, Channel]]:
        connection = connect(self.url())
        try:
            channel = connection.channel(timeout=TIMEOUT_SECONDS)
            declare(channel, len(self.policy().delays))
            yield connection, channel
        finally:
            close(connection)

    def dead(self, queue: WorkQueue, limit: int) -> list[dict[str, Any]]:
        """Describe the oldest dead letters. They stay where they are."""
        with self._open() as (_, channel):
            # Closing the connection without acknowledging returns them to the queue.
            return [describe(properties, body) for _, properties, body in self._take(channel, queue, limit)]

    def replay(self, queue: WorkQueue, limit: int, event_id: str | None = None) -> int:
        """Send dead letters to their queue again as a first attempt. With event_id, only that event."""
        sent = 0
        with self._open() as (connection, channel):
            outgoing = Confirmed(connection)
            for method, properties, body in self._take(channel, queue, limit):
                if event_id is None or properties.message_id == event_id:
                    # The dead letter is given up only after the broker has confirmed the new message.
                    outgoing.publish(WORK, queue.name, body, messages.replay(properties))
                    channel.basic_ack(method.delivery_tag)
                    sent += 1
        return sent

    @staticmethod
    def _take(channel: Channel, queue: WorkQueue, limit: int) -> Iterator[tuple[Any, pika.BasicProperties, bytes]]:
        for _ in range(limit):
            # The client declares only the answer for an empty queue.
            method, properties, body = cast(tuple[Any, Any, Any], channel.basic_get(queue.dead, timeout=TIMEOUT_SECONDS))
            if method is None:
                return
            yield method, properties, body

    def depths(self) -> dict[str, dict[str, int]]:
        """Messages that wait for a worker, for another attempt, and in the dead letters, for each queue."""
        with self._open() as (_, channel):
            def count(name: str) -> int:
                return channel.queue_declare(name, passive=True, timeout=TIMEOUT_SECONDS).method.message_count or 0
            retries = range(1, len(self.policy().delays) + 1)
            return {queue.name: {"ready": count(queue.name), "retrying": sum(count(queue.retry(attempt)) for attempt in retries),
                                 "dead": count(queue.dead)} for queue in QUEUES}


def describe(properties: pika.BasicProperties, body: bytes) -> dict[str, Any]:
    """What an operator needs to judge a dead letter. The body holds ids and codes only."""
    headers = properties.headers or {}
    try:
        event = json.loads(body)
    except ValueError:
        event = None
    deaths = headers.get("x-death") or [{}]
    return {"event_id": properties.message_id, "type": properties.type, "correlation_id": properties.correlation_id,
            "reason": headers.get(messages.FAILURE_REASON) or deaths[0].get("reason"),
            "failed_at": headers.get(messages.FAILED_AT), "attempts": headers.get(messages.ATTEMPT),
            "source_queue": headers.get(messages.SOURCE_QUEUE) or deaths[0].get("queue"),
            "headers": {name: value for name, value in headers.items() if name != "x-death"}, "event": event}
