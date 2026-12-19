"""Takes events from RabbitMQ, hands them to their handlers and decides what follows a failure."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import logging
import random
from threading import Event, Lock
from time import monotonic

import pika
from pika.adapters.thread_safe_connection import Channel

from App.modules.agents.application.ports import EventHandler, PublishFailed, Rejected
from App.modules.agents.domain.retry import RetryPolicy, backoff
from App.modules.agents.infrastructure.messaging import messages
from App.modules.agents.infrastructure.messaging.connection import TIMEOUT_SECONDS, Confirmed, close, connect
from App.modules.agents.infrastructure.messaging.topology import WORK, WorkQueue, declare
from App.modules.agents.infrastructure.telemetry.logs import correlation
from App.shared.infrastructure import telemetry


log = logging.getLogger(__name__)
PROCESSED = telemetry.counter("claims.events.processed", "Events a worker finished with: handled, sent to a retry or given up")
DURATION = telemetry.histogram("claims.event.duration", "Time a worker spent on an event")
RECONNECT_LIMIT_SECONDS = 30
GATE_STEP_SECONDS = 5


@dataclass(frozen=True)
class Route:
    queue: WorkQueue
    handle: EventHandler
    # Seconds until the services that the handler needs may be tried again. While it is positive, no work starts.
    wait: Callable[[], float] | None = None


def chosen(routes: Sequence[Route], names: Sequence[str]) -> tuple[Route, ...]:
    """The routes of the named queues, such as "analysis"."""
    return tuple(route for route in routes if route.queue.name.rsplit(".", 1)[-1] in names)


class Consumer:
    """Runs until stop() is called. A lost connection is opened again, and what was not acknowledged comes back.

    Each message is acknowledged only when it is settled: handled, stored in a retry queue or stored in the dead letters.
    A stop of the process at any other moment makes the broker deliver the message again.
    """

    def __init__(self, url: Callable[[], str], routes: Sequence[Route], *, concurrency: Callable[[], int],
                 policy: Callable[[], RetryPolicy], grace: Callable[[], float], beat: Callable[[], None] = lambda: None,
                 spread: Callable[[], float] = random.random, prefetch: Callable[[], int] | None = None,
                 queues: Callable[[], Sequence[str]] | None = None):
        self.url = url
        self.routes = routes
        self.concurrency = concurrency
        self.prefetch = prefetch or concurrency
        self.queues = queues
        self.policy = policy
        self.grace = grace
        self.beat = beat
        self.spread = spread
        self.stopping = Event()
        self.active = 0
        self.lock = Lock()

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        failures = 0
        pool = ThreadPoolExecutor(self.concurrency(), thread_name_prefix="events")
        try:
            while not self.stopping.is_set():
                started = monotonic()
                try:
                    self._serve(pool)
                except Exception as exc:
                    # A connection that held for a while starts the waits over.
                    failures = 1 if monotonic() - started > RECONNECT_LIMIT_SECONDS else failures + 1
                    wait = backoff(failures, limit=RECONNECT_LIMIT_SECONDS)
                    log.warning("The broker connection failed (%s), next attempt in %.0f s", type(exc).__name__, wait)
                    self.stopping.wait(wait)
        finally:
            # Work that outlasts the time to finish keeps its thread, and its event is delivered again.
            pool.shutdown(wait=False, cancel_futures=True)

    def _serve(self, pool: ThreadPoolExecutor) -> None:
        lost = Event()
        connection = connect(self.url(), on_close=lambda *_: lost.set())
        try:
            policy, size = self.policy(), self.concurrency()
            incoming = connection.channel(timeout=TIMEOUT_SECONDS)
            declare(incoming, len(policy.delays))
            outgoing = Confirmed(connection)
            # The broker hands out at most this many unacknowledged messages per queue.
            incoming.basic_qos(prefetch_count=self.prefetch(), timeout=TIMEOUT_SECONDS)
            routes = chosen(self.routes, self.queues()) if self.queues else self.routes
            tags = [incoming.basic_consume(route.queue.name, partial(self._received, pool, route, outgoing, policy),
                                           timeout=TIMEOUT_SECONDS) for route in routes]
            log.info("The worker is connected to the broker, takes %s and works on up to %d events at a time",
                     ", ".join(route.queue.name for route in routes), size)
            while not self.stopping.is_set() and not lost.is_set() and not outgoing.broken:
                self.beat()
                self.stopping.wait(1)
            if lost.is_set() or outgoing.broken:
                # Closing the connection returns every unacknowledged event to its queue.
                raise ConnectionError("connection_lost")
            # Take nothing new, and let the running work finish and be acknowledged.
            for tag in tags:
                incoming.basic_cancel(tag, timeout=TIMEOUT_SECONDS)
            deadline = monotonic() + self.grace()
            while self.active and monotonic() < deadline and not lost.is_set():
                lost.wait(0.2)
            if self.active:
                log.warning("Stopping with %d events still in work. The broker delivers them again.", self.active)
        finally:
            close(connection)

    def _received(self, pool: ThreadPoolExecutor, route: Route, outgoing: Confirmed, policy: RetryPolicy, channel: Channel,
                  method: pika.spec.Basic.Deliver, properties: pika.BasicProperties, body: bytes) -> None:
        """Runs in the thread of the channel and returns at once, so the next delivery is not held up."""
        with self.lock:
            self.active += 1
        pool.submit(self._work, route, outgoing, policy, channel, method.delivery_tag or 0, properties, body)

    def _work(self, route: Route, outgoing: Confirmed, policy: RetryPolicy, channel: Channel, tag: int,
              properties: pika.BasicProperties, body: bytes) -> None:
        try:
            self._settle(route, outgoing, policy, channel, tag, properties, body)
        except Exception as exc:
            # Nothing was acknowledged, so the broker delivers the event again.
            log.warning("An event could not be settled (%s)", type(exc).__name__)
        finally:
            with self.lock:
                self.active -= 1

    def _settle(self, route: Route, outgoing: Confirmed, policy: RetryPolicy, channel: Channel, tag: int,
                properties: pika.BasicProperties, body: bytes) -> None:
        queue = route.queue
        try:
            delivery = messages.decode(properties, body, policy)
            if delivery.event.type != queue.event:
                raise Rejected("unexpected_event")
        except Rejected as exc:
            log.error("A message in %s was refused (%s)", queue.name, exc)
            PROCESSED.add(1, {"queue": queue.name, "outcome": "dead"})
            self._bury(outgoing, channel, tag, queue, properties, body, str(exc))
            return
        event = delivery.event
        token = correlation.set(event.correlation_id)
        attributes = {"messaging.system": "rabbitmq", "messaging.destination.name": queue.name, "event.type": event.type,
                      "event.id": event.event_id, "correlation_id": event.correlation_id, "attempt": delivery.attempt}
        try:
            # Continues the trace that the message carries, so the request, the relay and this work are one trace.
            with telemetry.span(f"process {queue.name}", kind="consumer", parent=properties.headers or {}, root=True,
                                attributes=attributes) as current:
                if not self._ready(route):
                    channel.basic_nack(tag, requeue=True)
                    return
                started = monotonic()
                try:
                    route.handle(delivery)
                except Rejected as exc:
                    log.error("event_dead %s", describe(queue, delivery, reason=str(exc)))
                    self._count(current, queue, "dead", started, str(exc))
                    self._bury(outgoing, channel, tag, queue, properties, body, str(exc))
                except Exception as exc:
                    reason = type(exc).__name__
                    if delivery.last:
                        log.error("event_dead %s", describe(queue, delivery, reason=reason))
                        self._count(current, queue, "dead", started, reason)
                        self._bury(outgoing, channel, tag, queue, properties, body, reason)
                        return
                    # A service that asks for patience gets at least that much.
                    seconds = policy.delay(delivery.attempt, self.spread(), at_least=getattr(exc, "retry_after", 0))
                    log.warning("event_retry %s", describe(queue, delivery, reason=reason, retry_in_seconds=round(seconds, 1)))
                    self._count(current, queue, "retry", started, reason)
                    self._forward(outgoing, channel, tag, queue.retry(min(delivery.attempt, len(policy.delays))),
                                  messages.retry(properties, delivery.attempt, seconds, reason), body)
                else:
                    channel.basic_ack(tag)
                    self._count(current, queue, "handled", started)
                    log.info("event_handled %s", describe(queue, delivery, seconds=round(monotonic() - started, 2)))
        finally:
            correlation.reset(token)

    @staticmethod
    def _count(current, queue: WorkQueue, outcome: str, started: float, reason: str | None = None) -> None:
        if reason:
            telemetry.fail(current, reason)
        PROCESSED.add(1, {"queue": queue.name, "outcome": outcome})
        DURATION.record(monotonic() - started, {"queue": queue.name, "outcome": outcome})

    def _ready(self, route: Route) -> bool:
        """Hold the event while a service it needs is being left alone. Return False if the worker stops meanwhile."""
        while route.wait and (seconds := route.wait()) > 0:
            if self.stopping.wait(min(seconds, GATE_STEP_SECONDS)):
                break
        return not self.stopping.is_set()

    def _bury(self, outgoing: Confirmed, channel: Channel, tag: int, queue: WorkQueue, properties: pika.BasicProperties,
              body: bytes, reason: str) -> None:
        self._forward(outgoing, channel, tag, queue.dead, messages.dead(properties, queue.name, reason), body)

    @staticmethod
    def _forward(outgoing: Confirmed, channel: Channel, tag: int, queue: str, properties: pika.BasicProperties,
                 body: bytes) -> None:
        """Store the message in another queue, and give up the original only when the broker has confirmed the copy."""
        try:
            outgoing.publish(WORK, queue, body, properties)
        except PublishFailed as exc:
            # Returning the original at once would start the same work again without a pause. Opening the connection
            # again returns it too, and that waits longer after every failure.
            log.warning("A message for %s was not stored (%s). The connection is opened again.", queue, exc)
            outgoing.broken = True
            return
        channel.basic_ack(tag)


def describe(queue: WorkQueue, delivery, **more) -> str:
    event = delivery.event
    fields = {"queue": queue.name, "event_id": event.event_id, "type": event.type, "analysis_id": event.aggregate_id,
              "attempt": delivery.attempt, **more}
    return " ".join(f"{name}={value}" for name, value in fields.items())
