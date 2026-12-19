"""Events on a real RabbitMQ server: publish, consume, retry, dead letters, redelivery and a worker that dies."""

from datetime import datetime, timezone
import os
import subprocess
import sys
from threading import Event, Lock
import time
import unittest

import pika
import psycopg

from App.modules.agents.application.access import Actor
from App.modules.agents.application.ports import PublishFailed, Rejected, Unavailable
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.relay_events import RelayEvents
from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.domain.events import Envelope
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.messaging import messages
from App.modules.agents.infrastructure.messaging.consumer import Route
from App.modules.agents.infrastructure.persistence.connection import open_database
from App.modules.agents.infrastructure.messaging.publisher import RabbitPublisher
from App.modules.agents.infrastructure.messaging.topology import ANALYSIS, EVENTS, FINALIZATION, WORK
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from App.modules.agents.infrastructure.persistence.postgres_outbox import PostgresOutbox
from tests.agents.broker import POLICY, BrokerCase, wait_until
from tests.agents.database import DatabaseCase
from tests.agents.support import CLAIM, FakeModel, make_team
from tests.integration import integration


def event(name="e1", kind="claim.submitted", analysis="a1"):
    return Envelope(name, kind, 1, analysis, f"flow-{analysis}", datetime(2026, 6, 1, 12, tzinfo=timezone.utc))


class Handler:
    """Records every delivery with its time, and fails with the queued errors before it succeeds."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.deliveries = []
        self.times = []
        self.lock = Lock()

    def __call__(self, delivery):
        with self.lock:
            self.deliveries.append(delivery)
            self.times.append(time.monotonic())
            error = self.errors.pop(0) if self.errors else None
        if error:
            raise error

    @property
    def attempts(self):
        return [delivery.attempt for delivery in self.deliveries]


@integration("RABBITMQ_TEST_URL")
class PublishAndConsumeTests(BrokerCase):
    def test_an_event_reaches_its_handler_once_and_is_acknowledged(self):
        handler = Handler()
        self.consume(Route(ANALYSIS, handler))
        self.publisher.publish(event())
        wait_until(lambda: handler.deliveries)
        delivery = handler.deliveries[0]
        self.assertEqual((delivery.event, delivery.attempt, delivery.last, delivery.replayed), (event(), 1, False, False))
        wait_until(lambda: self.depths(ANALYSIS) == {"ready": 0, "retrying": 0, "dead": 0})
        time.sleep(0.5)
        self.assertEqual(len(handler.deliveries), 1)

    def test_each_queue_gets_only_its_own_events(self):
        analysis, finalization = Handler(), Handler()
        self.consume(Route(ANALYSIS, analysis), Route(FINALIZATION, finalization))
        for item in (event("e1"), event("e2", "review.recorded"), event("e3", "review.required"), event("e4", "decision.finalized"),
                     event("e5", "analysis.failed")):
            self.publisher.publish(item)  # the last three have no reader yet, and publishing them still succeeds
        wait_until(lambda: analysis.deliveries and finalization.deliveries)
        time.sleep(0.3)
        self.assertEqual([item.event.event_id for item in analysis.deliveries], ["e1"])
        self.assertEqual([item.event.event_id for item in finalization.deliveries], ["e2"])

    def test_events_wait_in_the_broker_until_a_worker_comes(self):
        for number in range(3):
            self.publisher.publish(event(f"e{number}"))
        self.assertEqual(self.depths(ANALYSIS)["ready"], 3)
        handler = Handler()
        self.consume(Route(ANALYSIS, handler))
        wait_until(lambda: len(handler.deliveries) == 3)
        self.assertEqual(sorted(item.event.event_id for item in handler.deliveries), ["e0", "e1", "e2"])

    def test_the_broker_hands_out_no_more_than_the_worker_can_do(self):
        release, started = Event(), []

        def slow(delivery):
            started.append(delivery.event.event_id)
            release.wait(20)
        self.consume(Route(ANALYSIS, slow), concurrency=1)
        for number in range(4):
            self.publisher.publish(event(f"e{number}"))
        wait_until(lambda: started)
        time.sleep(0.5)
        # One event is in work and the other three were not handed out, so another worker could take them.
        self.assertEqual((len(started), self.depths(ANALYSIS)["ready"]), (1, 3))
        release.set()
        wait_until(lambda: len(started) == 4)

    def test_a_worker_takes_only_the_queues_it_was_given(self):
        """So that analyses, which wait for a language model, and final decisions can have different numbers of workers."""
        analysis, finalization = Handler(), Handler()
        self.consume(Route(ANALYSIS, analysis), Route(FINALIZATION, finalization), queues=lambda: ("finalization",))
        self.publisher.publish(event("e1"))
        self.publisher.publish(event("e2", "review.recorded"))
        wait_until(lambda: finalization.deliveries)
        time.sleep(0.5)
        self.assertEqual((analysis.deliveries, self.depths(ANALYSIS)["ready"]), ([], 1))
        # A worker for the other queue takes what was left.
        self.consume(Route(ANALYSIS, analysis), Route(FINALIZATION, finalization), queues=lambda: ("analysis",))
        wait_until(lambda: analysis.deliveries)
        self.assertEqual([item.event.event_id for item in analysis.deliveries + finalization.deliveries], ["e1", "e2"])

    def test_the_number_of_events_handed_out_can_be_set_apart_from_the_threads(self):
        release, started = Event(), []

        def slow(delivery):
            started.append(delivery.event.event_id)
            release.wait(20)
        self.consume(Route(ANALYSIS, slow), concurrency=1, prefetch=lambda: 3)
        for number in range(5):
            self.publisher.publish(event(f"e{number}"))
        wait_until(lambda: started)
        wait_until(lambda: self.depths(ANALYSIS)["ready"] == 2)
        # One is in work, two more wait inside this worker, and two stay in the broker for another worker.
        self.assertEqual(len(started), 1)
        release.set()
        wait_until(lambda: len(started) == 5)

    def test_the_messages_are_stored_on_disk(self):
        self.publisher.publish(event())
        with self.channel() as channel:
            method, properties, body = channel.basic_get(ANALYSIS.name, auto_ack=True)
            self.assertIsNotNone(method)
            self.assertEqual((properties.delivery_mode, properties.message_id, properties.correlation_id, properties.type),
                             (2, "e1", "flow-a1", "claim.submitted"))
            self.assertNotIn(b"Baku", body)
            # Declaring a queue again as a temporary one is refused: the queues are durable.
            with self.assertRaises(pika.exceptions.ChannelClosedByBroker):
                channel.queue_declare(ANALYSIS.name, durable=False)


@integration("RABBITMQ_TEST_URL")
class RetryAndDeadLetterTests(BrokerCase):
    def test_a_failed_event_returns_after_its_wait_as_the_next_attempt(self):
        handler = Handler(ConnectionError("claim text"), TimeoutError())
        self.consume(Route(ANALYSIS, handler))
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.publisher.publish(event())
            wait_until(lambda: len(handler.deliveries) == 3)
            wait_until(lambda: self.depths(ANALYSIS) == {"ready": 0, "retrying": 0, "dead": 0})
        self.assertEqual((handler.attempts, [item.last for item in handler.deliveries]), ([1, 2, 3], [False, False, False]))
        waits = [later - earlier for earlier, later in zip(handler.times, handler.times[1:])]
        self.assertTrue(all(wait >= 0.28 for wait in waits), waits)
        retries = [line for line in logs.output if "event_retry" in line]
        self.assertEqual(len(retries), 2)
        self.assertIn("reason=ConnectionError", retries[0])
        self.assertIn("attempt=1", retries[0])
        self.assertNotIn("claim text", str(logs.output))

    def test_after_the_last_attempt_the_event_is_a_dead_letter_that_can_be_replayed(self):
        handler = Handler(*(ConnectionError() for _ in range(4)))
        self.consume(Route(FINALIZATION, handler))
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.publisher.publish(event(kind="review.recorded"))
            wait_until(lambda: self.depths(FINALIZATION)["dead"] == 1)
        self.assertEqual((handler.attempts, [item.last for item in handler.deliveries]), ([1, 2, 3, 4], [False, False, False, True]))
        self.assertEqual(sum("event_dead" in line for line in logs.output), 1)
        self.assertEqual(self.depths(FINALIZATION), {"ready": 0, "retrying": 0, "dead": 1})
        self.assertEqual(self.depths(ANALYSIS)["dead"], 0)

        # Looking never removes a dead letter, however often.
        for _ in range(25):
            (letter,) = self.broker.dead(FINALIZATION, 10)
        self.assertEqual((letter["event_id"], letter["type"], letter["correlation_id"], letter["reason"], letter["attempts"],
                          letter["source_queue"], letter["event"]["aggregate_id"]),
                         ("e1", "review.recorded", "flow-a1", "ConnectionError", 4, "claims.finalization", "a1"))
        self.assertEqual(letter["headers"]["x-last-error"], "ConnectionError")
        self.assertRegex(letter["failed_at"], r"^20\d\d-")
        self.assertEqual(self.broker.dead(ANALYSIS, 10), [])

        self.assertEqual(self.broker.replay(FINALIZATION, 10, event_id="another"), 0)
        self.assertEqual(self.broker.replay(FINALIZATION, 10, event_id="e1"), 1)
        wait_until(lambda: len(handler.deliveries) == 5)
        again = handler.deliveries[-1]
        self.assertEqual((again.attempt, again.last, again.replayed, again.event), (1, False, True, event(kind="review.recorded")))
        wait_until(lambda: self.depths(FINALIZATION) == {"ready": 0, "retrying": 0, "dead": 0})

    def test_an_event_that_can_never_be_handled_is_dead_at_once(self):
        handler = Handler(Rejected("analysis_not_found"))
        self.consume(Route(ANALYSIS, handler))
        with self.assertLogs("App.modules.agents", "ERROR"):
            self.publisher.publish(event())
            wait_until(lambda: self.depths(ANALYSIS)["dead"] == 1)
        self.assertEqual(handler.attempts, [1])
        self.assertEqual(self.broker.dead(ANALYSIS, 10)[0]["reason"], "analysis_not_found")

    def test_messages_that_cannot_be_read_are_dead_at_once_with_their_headers(self):
        handler = Handler()
        self.consume(Route(ANALYSIS, handler))
        body, properties = messages.encode(event("e9", "review.recorded"))
        with self.channel() as channel, self.assertLogs("App.modules.agents", "ERROR"):
            channel.basic_publish(WORK, ANALYSIS.name, b"not an event", pika.BasicProperties(message_id="m1", headers={"tenant": "north"}))
            channel.basic_publish(WORK, ANALYSIS.name, body, properties)  # an event of another queue
            wait_until(lambda: self.depths(ANALYSIS)["dead"] == 2)
        letters = {letter["event_id"]: letter for letter in self.broker.dead(ANALYSIS, 10)}
        self.assertEqual((letters["m1"]["reason"], letters["m1"]["headers"]["tenant"], letters["m1"]["event"]), ("invalid_message", "north", None))
        self.assertEqual(letters["e9"]["reason"], "unexpected_event")
        self.assertEqual(handler.deliveries, [])

    def test_a_service_that_asks_for_patience_gets_it(self):
        handler = Handler(Unavailable("model", retry_after=1.5))
        self.consume(Route(ANALYSIS, handler))
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.publisher.publish(event())
            wait_until(lambda: len(handler.deliveries) == 2)
        # Longer than the 0.3 seconds of the policy.
        self.assertGreaterEqual(handler.times[1] - handler.times[0], 1.45)

    def test_no_work_starts_while_a_needed_service_is_left_alone(self):
        handler, waits = Handler(), [30.0]
        self.consume(Route(ANALYSIS, handler, wait=lambda: waits[0]), Route(FINALIZATION, handler))
        self.publisher.publish(event("e1"))
        self.publisher.publish(event("e2", "review.recorded"))
        wait_until(lambda: handler.deliveries)
        time.sleep(0.7)
        # The decision needs none of the held services and went through. The analysis waits without using up attempts.
        self.assertEqual([item.event.event_id for item in handler.deliveries], ["e2"])
        waits[0] = 0.0
        wait_until(lambda: len(handler.deliveries) == 2, 10)
        self.assertEqual(handler.deliveries[1].attempt, 1)


@integration("RABBITMQ_TEST_URL")
class StopAndReconnectTests(BrokerCase):
    def test_a_stopping_worker_finishes_its_event_and_returns_the_ones_it_did_not_start(self):
        release, started, finished = Event(), [], []

        def slow(delivery):
            started.append(delivery.event.event_id)
            release.wait(20)
            finished.append(delivery.event.event_id)
        consumer = self.consume(Route(ANALYSIS, slow), Route(FINALIZATION, slow), concurrency=1)
        self.publisher.publish(event("e1"))
        wait_until(lambda: started)
        self.publisher.publish(event("e2", "review.recorded"))  # handed to the worker, but its one thread is busy
        wait_until(lambda: self.depths(FINALIZATION)["ready"] == 0)
        consumer.stop()
        time.sleep(0.5)
        release.set()
        wait_until(lambda: finished)
        wait_until(lambda: self.depths(FINALIZATION)["ready"] == 1)
        self.assertEqual((started, finished), (["e1"], ["e1"]))
        self.assertEqual(self.depths(ANALYSIS), {"ready": 0, "retrying": 0, "dead": 0})

    def test_a_worker_that_loses_its_connection_connects_again(self):
        handler = Handler()
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.consume(Route(ANALYSIS, handler))
            self.publisher.publish(event("e1"))
            wait_until(lambda: len(handler.deliveries) == 1)
            self.close_all_connections()
            wait_until(lambda: any("The broker connection failed" in line for line in logs.output))
            # The cut took the connection of the test's own publisher as well.
            self.publisher.close()
            self.publisher.publish(event("e2"))
            wait_until(lambda: len(handler.deliveries) == 2, 30)
        self.assertNotIn(self.broker_url, str(logs.output))

    def close_all_connections(self):
        """Make the broker drop every connection, as a network failure would."""
        container = os.getenv("RABBITMQ_TEST_CONTAINER")
        if not container:
            self.skipTest("Set RABBITMQ_TEST_CONTAINER to the name of the broker's container to cut connections")
        command = ["docker", "exec", container, "rabbitmqctl", "close_all_connections", "cut by a test"]
        subprocess.run(command, check=True, capture_output=True, timeout=60)

    def test_a_broker_that_is_away_fails_the_publish_without_showing_the_password(self):
        publisher = RabbitPublisher(lambda: "amqp://user:secret@127.0.0.1:1/%2F", lambda: POLICY)
        with self.assertRaises(PublishFailed) as raised:
            publisher.publish(event())
        self.assertNotIn("secret", str(raised.exception))
        self.assertFalse(publisher.connected())

    def test_the_publisher_connects_again_after_a_lost_connection(self):
        self.publisher.publish(event("e1"))
        self.publisher.connection.close()
        wait_until(lambda: not self.publisher.connected())
        with self.assertRaises(PublishFailed):
            self.publisher.publish(event("e2"))
        self.publisher.publish(event("e2"))
        self.assertEqual(self.depths(ANALYSIS)["ready"], 2)

    def test_an_event_that_no_queue_takes_fails_the_publish(self):
        self.publisher.publish(event("e0"))  # connects, which also declares the queues and their bindings
        with self.channel() as channel:
            channel.queue_unbind(ANALYSIS.name, EVENTS, ANALYSIS.event)
        try:
            with self.assertRaisesRegex(PublishFailed, "Unroutable"):
                self.publisher.publish(event())
        finally:
            with self.channel() as channel:
                channel.queue_bind(ANALYSIS.name, EVENTS, ANALYSIS.event)
        self.publisher.publish(event())
        self.assertEqual(self.depths(ANALYSIS)["ready"], 2)


@integration("DATABASE_TEST_URL")
@integration("RABBITMQ_TEST_URL")
class CrashRecoveryTests(DatabaseCase, BrokerCase):
    """A claim on its whole way: saved with its event, relayed, and analyzed by a worker that is killed halfway."""

    def setUp(self):
        super().setUp()
        self.repository = PostgresAnalyses(open_database(lambda: self.url, pooled=False))
        self.relay = RelayEvents(PostgresOutbox(open_database(lambda: self.url, pooled=False)), self.publisher, lambda: 10)

    def start_dying_worker(self):
        process = subprocess.Popen([sys.executable, "-B", "-m", "tests.agents.crashing_worker"], stdout=subprocess.PIPE, text=True,
                                   env={**os.environ, "DATABASE_URL": self.url, "RABBITMQ_URL": self.broker_url})
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        return process

    def rows(self, query):
        with psycopg.connect(self.url) as db:
            return db.execute(query).fetchall()

    def test_a_killed_worker_loses_nothing_and_repeats_no_finished_agent(self):
        analysis = AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        self.assertEqual(self.relay(), 1)
        process = self.start_dying_worker()
        self.assertEqual(process.stdout.readline().strip(), "ready")
        self.assertEqual(process.stdout.readline().strip(), "hanging")  # the claims and policy agents are done
        stored = self.repository.get(analysis.id)
        self.assertEqual((stored.status, stored.job.status, stored.job.attempts), ("running", "running", 1))
        process.kill()
        process.wait(30)

        # The broker notices the dead connection and delivers the event to the next worker.
        model = FakeModel()
        workflow = LangGraphWorkflow(make_team(model), checkpoints.open_checkpoints)
        self.consume(Route(ANALYSIS, RunAnalysis(self.repository, workflow)))
        wait_until(lambda: self.repository.get(analysis.id).status == "awaiting_review", 60)
        stored = self.repository.get(analysis.id)
        self.assertEqual(model.names, ["QuestionsOutput", "LegalOutput", "RisksOutput"])
        self.assertEqual([(step.agent, step.status) for step in stored.state.steps],
                         [(name, "completed") for name in ("claims", "policy", "legal", "risk")])
        self.assertEqual((stored.state.recommendation.outcome, stored.job.status), ("approve", "succeeded"))
        self.assertEqual(self.rows("SELECT type FROM outbox_events ORDER BY occurred_at"), [("claim.submitted",), ("review.required",)])
        self.assertEqual(self.rows("SELECT consumer, count(*) FROM processed_events GROUP BY consumer"), [("analysis", 1)])
        wait_until(lambda: self.depths(ANALYSIS) == {"ready": 0, "retrying": 0, "dead": 0})

    def test_an_event_that_the_relay_published_twice_is_handled_once(self):
        analysis = AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        self.assertEqual(self.relay(), 1)
        with psycopg.connect(self.url) as db:  # as if the relay had died between publishing and marking
            db.execute("UPDATE outbox_events SET published_at = NULL")
        self.assertEqual(self.relay(), 1)
        self.assertEqual(self.depths(ANALYSIS)["ready"], 2)
        model = FakeModel()
        workflow = LangGraphWorkflow(make_team(model), checkpoints.open_checkpoints)
        self.consume(Route(ANALYSIS, RunAnalysis(self.repository, workflow)))
        wait_until(lambda: self.depths(ANALYSIS) == {"ready": 0, "retrying": 0, "dead": 0} and
                   self.repository.get(analysis.id).status == "awaiting_review", 60)
        time.sleep(0.5)
        self.assertEqual(len(model.requests), 5)  # each of the five model calls of one analysis, once
        self.assertEqual(self.rows("SELECT type, count(*) FROM outbox_events GROUP BY type ORDER BY type"),
                         [("claim.submitted", 1), ("review.required", 1)])
        self.assertEqual(self.rows("SELECT count(*) FROM processed_events"), [(1,)])


if __name__ == "__main__":
    unittest.main()
