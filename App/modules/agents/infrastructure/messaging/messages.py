"""Events as RabbitMQ messages. The body holds ids and codes, never text of a claim."""

from datetime import datetime, timezone
import json
from typing import Any

import pika

from App.modules.agents.application.ports import Rejected
from App.modules.agents.application.serialization import dump, load
from App.modules.agents.domain.events import Delivery, Envelope, known
from App.modules.agents.domain.retry import RetryPolicy
from App.shared.infrastructure.telemetry import TRACEPARENT


ATTEMPT = "x-attempt"
REPLAYED = "x-replayed"
# Added when an event is given up. The headers it arrived with stay as they are.
FAILURE_REASON = "x-failure-reason"
FAILED_AT = "x-failed-at"
SOURCE_QUEUE = "x-source-queue"
LAST_ERROR = "x-last-error"
PERSISTENT = 2


def encode(event: Envelope, trace: str | None = None) -> tuple[bytes, pika.BasicProperties]:
    """The trace travels in a header. Retries, dead letters and replays copy the headers, so it stays with the event."""
    properties = pika.BasicProperties(
        content_type="application/json", delivery_mode=PERSISTENT, message_id=event.event_id, type=event.type,
        correlation_id=event.correlation_id, timestamp=int(event.occurred_at.timestamp()),
        headers={ATTEMPT: 1, **({TRACEPARENT: trace} if trace else {})})
    return json.dumps(dump(event)).encode(), properties


def decode(properties: pika.BasicProperties, body: bytes, policy: RetryPolicy) -> Delivery:
    """Raise Rejected for a message that this code cannot read. No later attempt would read it either."""
    try:
        event = load(Envelope, json.loads(body))
    except ValueError:
        raise Rejected("invalid_message") from None
    if not known(event):
        raise Rejected("unknown_event")
    headers = properties.headers or {}
    attempt = headers.get(ATTEMPT)
    attempt = attempt if type(attempt) is int and attempt > 0 else 1
    return Delivery(event, attempt, policy.last(attempt), bool(headers.get(REPLAYED)))


def copy(properties: pika.BasicProperties, **headers: Any) -> pika.BasicProperties:
    """The same message with changed headers. None removes a header. A waiting time is not copied."""
    merged = {**(properties.headers or {}), **headers}
    return pika.BasicProperties(
        content_type=properties.content_type, delivery_mode=PERSISTENT, message_id=properties.message_id,
        type=properties.type, correlation_id=properties.correlation_id, timestamp=properties.timestamp,
        headers={name: value for name, value in merged.items() if value is not None})


def retry(properties: pika.BasicProperties, attempt: int, seconds: float, error: str) -> pika.BasicProperties:
    """For the retry queue: the number of the next attempt and how long to wait for it."""
    waiting = copy(properties, **{ATTEMPT: attempt + 1, LAST_ERROR: error, REPLAYED: None})
    waiting.expiration = str(max(1, round(seconds * 1000)))
    return waiting


def dead(properties: pika.BasicProperties, queue: str, reason: str) -> pika.BasicProperties:
    return copy(properties, **{FAILURE_REASON: reason, FAILED_AT: datetime.now(timezone.utc).isoformat(timespec="seconds"),
                               SOURCE_QUEUE: queue})


def replay(properties: pika.BasicProperties) -> pika.BasicProperties:
    """For a new start by an operator: the first attempt again, without the marks of the failure."""
    cleared = dict.fromkeys((FAILURE_REASON, FAILED_AT, SOURCE_QUEUE, LAST_ERROR, "x-death", "x-first-death-reason",
                             "x-first-death-queue", "x-first-death-exchange", "x-last-death-reason", "x-last-death-queue",
                             "x-last-death-exchange", "x-delivery-count"))
    return copy(properties, **{**cleared, ATTEMPT: 1, REPLAYED: True})
