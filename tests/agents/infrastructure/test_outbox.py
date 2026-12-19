"""The outbox on a real PostgreSQL server, with the relay that empties it."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
import unittest
from unittest.mock import patch

import psycopg

from App.modules.agents.application.use_cases.relay_events import RelayEvents
from App.modules.agents.domain.events import AnalysisFailed, ClaimSubmitted, ReviewRecorded, envelope
from App.modules.agents.infrastructure.persistence import postgres_outbox
from App.modules.agents.infrastructure.persistence.connection import open_database
from App.modules.agents.infrastructure.persistence.postgres_outbox import PostgresOutbox
from App.shared.application.errors import StorageFailure
from tests.agents.database import DatabaseCase
from tests.agents.support import FakePublisher
from tests.integration import integration


NOW = datetime.now(timezone.utc)


@integration("DATABASE_TEST_URL")
class PostgresOutboxTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.outbox = PostgresOutbox(open_database(lambda: self.url, pooled=False))

    def write(self, *events):
        with psycopg.connect(self.url) as db:
            postgres_outbox.write(db.cursor(), events)

    def submitted(self, name, age=0.0):
        return ClaimSubmitted(aggregate_id=name, correlation_id=name, event_id=f"event-{name}", occurred_at=datetime.now(timezone.utc) - timedelta(seconds=age))

    def rows(self):
        with psycopg.connect(self.url) as db:
            return db.execute("SELECT id, published_at IS NOT NULL, attempts, last_error, next_attempt_at > now() "
                              "FROM outbox_events ORDER BY occurred_at, id").fetchall()

    def test_events_are_stored_as_they_were_written(self):
        failed = AnalysisFailed(aggregate_id="a1", correlation_id="c1", stage="analysis", reason="TimeoutError")
        self.write(failed)
        with self.outbox.batch(10) as batch:
            (pending,) = batch.events
        self.assertEqual((pending.event, pending.attempts), (envelope(failed), 0))

    def test_the_oldest_events_come_first_and_published_ones_never_again(self):
        self.write(self.submitted("a1", 5), self.submitted("a2", 30), self.submitted("a3", 10))
        with self.outbox.batch(2) as batch:
            self.assertEqual([item.event.aggregate_id for item in batch.events], ["a2", "a3"])
            for item in batch.events:
                batch.published(item.event.event_id)
        with self.outbox.batch(10) as batch:
            self.assertEqual([item.event.aggregate_id for item in batch.events], ["a1"])
        self.assertEqual([row[:2] for row in self.rows()], [("event-a2", True), ("event-a3", True), ("event-a1", False)])

    def test_a_postponed_event_waits_and_keeps_its_error(self):
        self.write(self.submitted("a1"))
        with self.outbox.batch(10) as batch:
            batch.postponed("event-a1", 60, "NackError")
        self.assertEqual(self.rows(), [("event-a1", False, 1, "NackError", True)])
        with self.outbox.batch(10) as batch:
            self.assertEqual(batch.events, [])
        with psycopg.connect(self.url) as db:
            db.execute("UPDATE outbox_events SET next_attempt_at = now()")
        with self.outbox.batch(10) as batch:
            self.assertEqual([item.attempts for item in batch.events], [1])
            batch.published("event-a1")
        self.assertEqual(self.rows(), [("event-a1", True, 1, None, False)])

    def test_a_batch_that_fails_marks_nothing(self):
        self.write(self.submitted("a1"))
        with self.assertRaises(RuntimeError), self.outbox.batch(10) as batch:
            batch.published("event-a1")
            raise RuntimeError("stopped")
        self.assertEqual(self.rows(), [("event-a1", False, 0, None, False)])

    def test_two_relays_never_take_the_same_event(self):
        self.write(*(self.submitted(f"a{number}", number) for number in range(10)))
        both_hold_their_events = Barrier(2, timeout=10)

        def take(_):
            with self.outbox.batch(6) as batch:
                both_hold_their_events.wait()
                for item in batch.events:
                    batch.published(item.event.event_id)
                return [item.event.event_id for item in batch.events]
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(take, range(2))
        self.assertEqual(sorted(map(len, (first, second))), [4, 6])
        self.assertFalse(set(first) & set(second))
        self.assertTrue(all(row[1] for row in self.rows()))

    def test_after_a_restore_the_events_of_unfinished_analyses_are_published_again(self):
        """A restored database says "published" for events that the queues delivered long ago and whose effect is gone."""
        def decided(name):
            return ReviewRecorded(aggregate_id=name, correlation_id=name, event_id=f"decision-{name}", action="approve")
        analyses = {"runs": "running", "handled": "running", "waits": "awaiting_review", "finishing": "finalizing",
                    "done": "completed", "failed": "failed"}
        with psycopg.connect(self.url) as db:
            for name, status in analyses.items():
                db.execute("INSERT INTO claim_analyses VALUES (%s, 'one@example.com', %s, '{}', NULL, now(), now())", (name, status))
            # A worker handled this event, and only its last statement is missing from the copy.
            db.execute("INSERT INTO processed_events (consumer, event_id) VALUES ('analysis', 'event-handled')")
        self.write(*(self.submitted(name) for name in analyses), decided("finishing"), decided("done"), self.submitted("not-yet"))
        with self.outbox.batch(20) as batch:
            for item in batch.events:
                if item.event.event_id == "event-runs":
                    batch.postponed(item.event.event_id, 0, "broker away")
                if item.event.aggregate_id != "not-yet":
                    batch.published(item.event.event_id)

        self.assertEqual(self.outbox.publish_unfinished(), 2)
        with self.outbox.batch(20) as batch:
            self.assertEqual(sorted((item.event.event_id, item.attempts) for item in batch.events),
                             [("decision-finishing", 0), ("event-not-yet", 0), ("event-runs", 0)])
        self.assertEqual(self.outbox.publish_unfinished(), 0)  # they wait already

    def test_the_lag_is_the_age_of_the_oldest_waiting_event(self):
        self.assertEqual(self.outbox.waiting(), (0, 0.0))
        self.write(self.submitted("a1", 90), self.submitted("a2", 20))
        count, lag = self.outbox.waiting()
        self.assertEqual(count, 2)
        self.assertTrue(89 < lag < 150, lag)
        with self.outbox.batch(1) as batch:
            batch.published("event-a1")
        count, lag = self.outbox.waiting()
        self.assertEqual(count, 1)
        self.assertTrue(19 < lag < 80, lag)


@integration("DATABASE_TEST_URL")
class RelayOnPostgresTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.outbox = PostgresOutbox(open_database(lambda: self.url, pooled=False))
        with psycopg.connect(self.url) as db:
            postgres_outbox.write(db.cursor(), [
                ClaimSubmitted(aggregate_id="a1", correlation_id="a1", occurred_at=NOW - timedelta(seconds=3)),
                ReviewRecorded(aggregate_id="a1", correlation_id="a1", action="approve", occurred_at=NOW - timedelta(seconds=2)),
                ClaimSubmitted(aggregate_id="a2", correlation_id="a2", occurred_at=NOW - timedelta(seconds=1))])

    def relay(self, publisher, batch=10):
        return RelayEvents(self.outbox, publisher, lambda: batch)

    def test_everything_is_published_once_while_the_broker_answers(self):
        publisher = FakePublisher()
        relay = self.relay(publisher, batch=2)
        self.assertEqual([relay(), relay(), relay()], [2, 1, 0])
        self.assertEqual([(event.type, event.aggregate_id) for event in publisher.published],
                         [("claim.submitted", "a1"), ("review.recorded", "a1"), ("claim.submitted", "a2")])
        self.assertEqual(self.outbox.waiting()[0], 0)

    def test_what_the_broker_refuses_stays_and_is_published_later(self):
        publisher = FakePublisher("review.recorded")
        relay = self.relay(publisher)
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.assertEqual(relay(), 1)
        self.assertEqual(relay(), 1)  # the events behind the refused one
        self.assertEqual(self.outbox.waiting()[0], 1)
        publisher.failing.clear()
        self.assertEqual(relay(), 0)  # the refused event is not due yet
        with psycopg.connect(self.url) as db:
            db.execute("UPDATE outbox_events SET next_attempt_at = now()")
        self.assertEqual(relay(), 1)
        self.assertEqual([event.type for event in publisher.published], ["claim.submitted", "claim.submitted", "review.recorded"])
        self.assertEqual(self.outbox.waiting()[0], 0)

    def test_a_relay_that_dies_after_publishing_publishes_again(self):
        publisher = FakePublisher()
        with patch.object(postgres_outbox.PostgresBatch, "published", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.relay(publisher)()
        self.assertEqual((len(publisher.published), self.outbox.waiting()[0]), (1, 3))
        self.assertEqual(self.relay(publisher)(), 3)
        ids = [event.event_id for event in publisher.published]
        self.assertEqual((len(ids), len(set(ids))), (4, 3))  # one event went out twice, with the same id


class UnreachableTests(unittest.TestCase):
    def test_errors_do_not_contain_the_address(self):
        outbox = PostgresOutbox(open_database(lambda: "postgresql://user:secret@127.0.0.1:1/none", pooled=False))
        with self.assertLogs("App.modules.agents", "ERROR") as logs, self.assertRaises(StorageFailure) as raised:
            outbox.waiting()
        self.assertNotIn("secret", f"{logs.output}{raised.exception}")
        with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(StorageFailure), outbox.batch(1):
            self.fail("A batch was given out without a database")


if __name__ == "__main__":
    unittest.main()
