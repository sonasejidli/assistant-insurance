"""A clean RabbitMQ topology for one test, and workers that run beside the test."""

from contextlib import contextmanager
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch
import warnings

from App.modules.agents.domain.retry import RetryPolicy
from App.modules.agents.infrastructure.messaging.connection import close, connect
from App.modules.agents.infrastructure.messaging.consumer import Consumer
from App.modules.agents.infrastructure.messaging.dead_letters import Broker
from App.modules.agents.infrastructure.messaging.publisher import RabbitPublisher
from App.modules.agents.infrastructure.messaging.topology import QUEUES, declare


# Short waits keep the tests fast. Three waits allow four attempts, as in production.
POLICY = RetryPolicy((0.3, 0.3, 0.3), 0)
FAST = {"EVENT_RETRY_DELAYS_SECONDS": "0.3,0.3,0.3", "EVENT_RETRY_JITTER": "0", "OUTBOX_POLL_MS": "50"}


def wait_until(condition, seconds=15.0, message="The expected state was not reached"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError(message)


class BrokerCase(unittest.TestCase):
    """Empties every queue first, because the tests share one broker and run one after the other."""

    def setUp(self):
        super().setUp()
        # The client closes the two sockets that wake its I/O thread only when the connection object is collected.
        warnings.filterwarnings("ignore", "unclosed <socket", ResourceWarning)
        self.broker_url = os.environ["RABBITMQ_TEST_URL"]
        self.enterContext(patch.dict(os.environ, {"RABBITMQ_URL": self.broker_url, **FAST}))
        with self.channel() as channel:
            declare(channel, len(POLICY.delays))
            for queue in QUEUES:
                for name in (queue.name, queue.dead, *(queue.retry(attempt) for attempt in range(1, len(POLICY.delays) + 1))):
                    channel.queue_purge(name)
        self.broker = Broker(lambda: self.broker_url, lambda: POLICY)
        self.publisher = RabbitPublisher(lambda: self.broker_url, lambda: POLICY)
        self.addCleanup(self.publisher.close)

    @contextmanager
    def channel(self):
        connection = connect(self.broker_url)
        try:
            yield connection.channel()
        finally:
            close(connection)

    def consume(self, *routes, concurrency=2, grace=10.0, **options):
        """Start a worker that runs until the test ends."""
        consumer = Consumer(lambda: self.broker_url, routes, concurrency=lambda: concurrency, policy=lambda: POLICY,
                            grace=lambda: grace, **options)
        self.run_beside(consumer.run, consumer.stop)
        return consumer

    def run_beside(self, run, stop):
        """Run something in a thread until the test ends, or until the returned function is called."""
        thread = Thread(target=run, daemon=True)
        thread.start()

        def end():
            stop()
            thread.join(30)
            self.assertFalse(thread.is_alive(), "The background work did not stop")
        self.addCleanup(end)
        return end

    def depths(self, queue):
        return self.broker.depths()[queue.name]
