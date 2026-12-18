"""The exchanges and queues of the claim events in RabbitMQ.

    claims.events (topic)   every event, routed by its type
        claim.submitted  -> claims.analysis
        review.recorded  -> claims.finalization
    claims.work (direct)    retries and dead letters, routed by the name of the queue
        claims.analysis.retry.1 .. N   wait here, then return to claims.analysis
        claims.analysis.dead           after the last attempt
        (the same for claims.finalization)

Everything is durable, so a restart of the broker loses nothing.
"""

from dataclasses import dataclass
from typing import Any, Protocol

from App.modules.agents.domain.events import ClaimSubmitted, ReviewRecorded


EVENTS = "claims.events"
WORK = "claims.work"
QUORUM = {"x-queue-type": "quorum"}


@dataclass(frozen=True)
class WorkQueue:
    name: str
    event: str  # the type of the events it receives

    def retry(self, attempt: int) -> str:
        """Where an event waits after this failed attempt."""
        return f"{self.name}.retry.{attempt}"

    @property
    def dead(self) -> str:
        return f"{self.name}.dead"


ANALYSIS = WorkQueue("claims.analysis", ClaimSubmitted.name)
FINALIZATION = WorkQueue("claims.finalization", ReviewRecorded.name)
QUEUES = (ANALYSIS, FINALIZATION)


class Declares(Protocol):
    def exchange_declare(self, exchange: str, exchange_type: str = ..., *, durable: bool = ...) -> Any: ...

    def queue_declare(self, queue: str, *, durable: bool = ..., arguments: dict[str, Any] | None = ...) -> Any: ...

    def queue_bind(self, queue: str, exchange: str, routing_key: str | None = ...) -> Any: ...


def declare(channel: Declares, retries: int) -> None:
    """Create what is missing. Every process does this before it publishes or consumes, so the order of their starts is free."""
    channel.exchange_declare(EVENTS, "topic", durable=True)
    channel.exchange_declare(WORK, "direct", durable=True)
    for queue in QUEUES:
        # Without a delivery limit, looking at a dead letter again and again never removes it.
        channel.queue_declare(queue.dead, durable=True, arguments={**QUORUM, "x-delivery-limit": -1})
        channel.queue_bind(queue.dead, WORK, queue.dead)
        # What the broker itself gives up on, such as an event that was delivered too often, is dead as well.
        channel.queue_declare(queue.name, durable=True, arguments={
            **QUORUM, "x-dead-letter-exchange": WORK, "x-dead-letter-routing-key": queue.dead})
        channel.queue_bind(queue.name, EVENTS, queue.event)
        channel.queue_bind(queue.name, WORK, queue.name)
        for attempt in range(1, retries + 1):
            # Each message brings its own waiting time. When it is over, the broker moves the message back, and
            # with this strategy it does so without ever dropping one. A long wait in front delays shorter ones behind it.
            channel.queue_declare(queue.retry(attempt), durable=True, arguments={
                **QUORUM, "x-dead-letter-exchange": WORK, "x-dead-letter-routing-key": queue.name,
                "x-dead-letter-strategy": "at-least-once", "x-overflow": "reject-publish"})
            channel.queue_bind(queue.retry(attempt), WORK, queue.retry(attempt))
