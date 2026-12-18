"""Storage of analyses on a real PostgreSQL server."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from alembic import command
from alembic.config import Config
import psycopg
from sqlalchemy import create_engine, make_url

from App.modules.agents import module as agents
from App.modules.agents.application.ports import Receipt
from App.modules.agents.domain.decision import Recommendation, Review
from App.modules.agents.domain.events import ClaimSubmitted, HumanReviewRequired, ReviewRecorded
from App.modules.agents.domain.state import Analysis, AnalysisState, Job
from App.modules.agents.infrastructure.persistence import migrate
from App.modules.agents.infrastructure.persistence.connection import connect
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from App.shared.application.errors import StorageFailure
from tests.agents.database import DatabaseCase
from tests.agents.support import CLAIM
from tests.integration import integration


NOW = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
REVIEW = Review("edit", "expert@example.com", NOW, "Part of it", "approve", Decimal("300.00"), "AZN")


@integration("DATABASE_TEST_URL")
class PostgresAnalysesTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.repository = PostgresAnalyses(lambda: self.url)

    def create(self, name="a1", owner="one@example.com", status="running", age=0, events=()):
        created = NOW - timedelta(minutes=age)
        analysis = Analysis(name, owner, status, AnalysisState(CLAIM), created, created)
        self.repository.create(analysis, events)
        return analysis

    def rows(self, query):
        with psycopg.connect(self.url) as db:
            return db.execute(query).fetchall()

    def outbox(self):
        return self.rows("SELECT type, aggregate_id, correlation_id, payload, published_at FROM outbox_events ORDER BY occurred_at, type")

    def test_an_analysis_is_stored_completely(self):
        analysis = self.create()
        self.assertEqual(self.repository.get("a1"), analysis)
        self.assertIsNone(self.repository.get("a2"))

    def test_the_status_changes_only_from_the_expected_one(self):
        analysis = self.create()
        state = replace(analysis.state, recommendation=Recommendation("approve", ("x",), Decimal("1200.50"), "AZN"))
        self.assertTrue(self.repository.update("a1", "awaiting_review", expected="running", state=state))
        self.assertFalse(self.repository.update("a1", "failed", expected="running", error="TimeoutError"))
        stored = self.repository.get("a1")
        self.assertEqual((stored.status, stored.state, stored.error), ("awaiting_review", state, None))

    def test_only_one_of_several_reviews_is_recorded(self):
        self.create(status="awaiting_review")
        with ThreadPoolExecutor(8) as pool:
            reviews = [replace(REVIEW, reviewer=f"expert{number}@example.com") for number in range(8)]
            accepted = list(pool.map(lambda review: self.repository.record_review("a1", review), reviews))
        self.assertEqual(accepted.count(True), 1)
        stored = self.repository.get("a1")
        self.assertEqual((stored.status, stored.state.review), ("finalizing", reviews[accepted.index(True)]))

    def test_a_review_that_cannot_be_saved_changes_nothing(self):
        self.create(status="awaiting_review")
        with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(StorageFailure):
            self.repository.record_review("a1", replace(REVIEW, action="unknown"))
        self.assertEqual(self.repository.get("a1").status, "awaiting_review")

    def test_lists(self):
        self.create("a1", age=3)
        self.create("a2", "two@example.com", "awaiting_review", age=2)
        self.create("a3", status="finalizing", age=1)

        def found(submitted_by=None, status=None, limit=10):
            return [item.id for item in self.repository.find(submitted_by=submitted_by, status=status, limit=limit)]
        self.assertEqual(found(), ["a3", "a2", "a1"])
        self.assertEqual(found(limit=1), ["a3"])
        self.assertEqual(found("one@example.com"), ["a3", "a1"])
        self.assertEqual(found(status="awaiting_review"), ["a2"])

    def test_one_worker_at_a_time(self):
        with self.repository.lock("a1") as first, self.repository.lock("a1") as second, self.repository.lock("a2") as other:
            self.assertEqual((first, second, other), (True, False, True))
        with self.repository.lock("a1", wait=True) as again:
            self.assertTrue(again)

    def test_migrating_again_keeps_the_data(self):
        self.create()
        agents.upgrade_database()
        self.assertIsNotNone(self.repository.get("a1"))
        with psycopg.connect(self.url) as db:
            self.assertEqual(db.execute("SELECT version_num FROM agents_schema_version").fetchall(), [("0002",)])

    def alembic(self, action, revision):
        config = Config()
        config.set_main_option("script_location", str(Path(migrate.__file__).with_name("migrations")).replace("%", "%%"))
        engine = create_engine(make_url(self.url).set(drivername="postgresql+psycopg"))
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            action(config, revision)

    def test_work_that_the_earlier_version_left_unfinished_gets_its_events(self):
        self.alembic(command.downgrade, "0001")
        with psycopg.connect(self.url) as db:
            for name, status in (("a1", "running"), ("a2", "awaiting_review"), ("a3", "finalizing"), ("a4", "completed"),
                                 ("a5", "failed")):
                db.execute("INSERT INTO claim_analyses VALUES (%s, 'one@example.com', %s, '{}', NULL, now(), now())", (name, status))
            db.execute("INSERT INTO claim_reviews VALUES ('a3', 'reject', 'expert@example.com', now(), 'No', NULL, NULL, NULL)")
        self.alembic(command.upgrade, "head")
        self.assertEqual([row[:4] for row in self.outbox()],
                         [("claim.submitted", "a1", "a1", {}), ("review.recorded", "a3", "a3", {"action": "reject"})])
        self.assertEqual(self.rows("SELECT id, job_status, job_attempts FROM claim_analyses ORDER BY id"),
                         [("a1", "pending", 0), ("a2", "succeeded", 0), ("a3", "pending", 0), ("a4", "succeeded", 0),
                          ("a5", "failed", 0)])

    def test_a_claim_and_its_event_are_saved_together(self):
        submitted = ClaimSubmitted(aggregate_id="a1", correlation_id="c1")
        analysis = self.create(events=(submitted,))
        self.assertEqual(self.repository.get("a1").job, Job("pending", 0))
        self.assertEqual(self.outbox(), [("claim.submitted", "a1", "c1", {}, None)])
        # The same event cannot be written twice, and then the second claim is not saved either.
        with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(StorageFailure):
            self.repository.create(replace(analysis, id="a2"), (submitted,))
        self.assertIsNone(self.repository.get("a2"))

    def test_a_decision_and_its_event_are_saved_together(self):
        self.create(status="awaiting_review")
        recorded = ReviewRecorded(aggregate_id="a1", correlation_id="a1", action="edit")
        self.assertTrue(self.repository.record_review("a1", REVIEW, (recorded,)))
        stored = self.repository.get("a1")
        self.assertEqual((stored.status, stored.state.review, stored.job), ("finalizing", REVIEW, Job("pending", 0)))
        self.assertEqual(self.outbox(), [("review.recorded", "a1", "a1", {"action": "edit"}, None)])
        self.assertFalse(self.repository.record_review("a1", REVIEW, (ReviewRecorded(aggregate_id="a1", correlation_id="a1", action="edit"),)))
        self.assertEqual(len(self.outbox()), 1)

    def test_a_decision_whose_event_cannot_be_saved_is_not_saved_either(self):
        self.create(status="awaiting_review")
        recorded = ReviewRecorded(aggregate_id="a1", correlation_id="a1", action="edit")
        self.create("a2", events=(recorded,))
        with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(StorageFailure):
            self.repository.record_review("a1", REVIEW, (recorded,))
        stored = self.repository.get("a1")
        self.assertEqual((stored.status, stored.state.review), ("awaiting_review", None))
        self.assertEqual(self.rows("SELECT count(*) FROM claim_reviews"), [(0,)])

    def test_a_change_its_event_and_its_receipt_are_saved_together_once(self):
        self.create()
        receipt = Receipt("analysis", "e1")
        self.assertFalse(self.repository.processed(receipt))
        waiting = HumanReviewRequired(aggregate_id="a1", correlation_id="a1")
        self.assertTrue(self.repository.update("a1", "awaiting_review", expected="running", job=Job("succeeded", 2), events=(waiting,),
                                               receipt=receipt))
        stored = self.repository.get("a1")
        self.assertEqual((stored.status, stored.job, self.repository.processed(receipt)), ("awaiting_review", Job("succeeded", 2), True))
        self.assertEqual([row[0] for row in self.outbox()], ["review.required"])
        # The same event again, even if the status would fit: nothing is saved.
        again = HumanReviewRequired(aggregate_id="a1", correlation_id="a1")
        self.assertFalse(self.repository.update("a1", "failed", expected="awaiting_review", error="x", events=(again,), receipt=receipt))
        self.assertEqual((self.repository.get("a1").status, len(self.outbox())), ("awaiting_review", 1))
        self.assertFalse(self.repository.processed(Receipt("finalization", "e1")))

    def test_without_the_change_there_is_no_receipt_and_no_event(self):
        self.create(status="awaiting_review")
        receipt = Receipt("analysis", "e1")
        waiting = HumanReviewRequired(aggregate_id="a1", correlation_id="a1")
        self.assertFalse(self.repository.update("a1", "awaiting_review", expected="running", events=(waiting,), receipt=receipt))
        self.assertEqual((self.repository.processed(receipt), self.outbox()), (False, []))
        # An event that cannot be saved takes the change and the receipt with it.
        taken = ClaimSubmitted(aggregate_id="a2", correlation_id="a2")
        self.create("a2", events=(taken,))
        with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(StorageFailure):
            self.repository.update("a1", "finalizing", expected="awaiting_review", events=(taken,), receipt=receipt)
        self.assertEqual((self.repository.get("a1").status, self.repository.processed(receipt)), ("awaiting_review", False))

    def test_the_progress_of_the_work_is_noted_without_touching_anything_else(self):
        analysis = self.create()
        self.repository.track("a1", Job("running", 3))
        self.assertEqual(self.repository.get("a1"), replace(analysis, job=Job("running", 3)))

    def test_statements_have_a_time_limit_and_the_schema_of_the_address_is_kept(self):
        with patch.dict(os.environ, {"AGENT_DB_STATEMENT_TIMEOUT_MS": "200"}), connect(self.url) as db:
            self.assertEqual(db.execute("SHOW statement_timeout").fetchone(), ("200ms",))
            self.assertEqual(db.execute("SELECT count(*) FROM claim_analyses").fetchone(), (0,))
            with self.assertRaises(psycopg.errors.QueryCanceled):
                db.execute("SELECT pg_sleep(2)")


class UnreachableTests(unittest.TestCase):
    def test_errors_do_not_contain_the_address(self):
        repository = PostgresAnalyses(lambda: "postgresql://user:secret@127.0.0.1:1/none")
        with self.assertLogs("App.modules.agents", "ERROR") as logs, self.assertRaises(StorageFailure) as raised:
            repository.get("a1")
        self.assertNotIn("secret", f"{logs.output}{raised.exception}")
        with self.assertRaises(StorageFailure), repository.lock("a1"):
            self.fail("The lock was given out without a database")


if __name__ == "__main__":
    unittest.main()
