"""Storage of analyses on a real PostgreSQL server."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

import psycopg

from App.modules.agents import module as agents
from App.modules.agents.domain.decision import Recommendation, Review
from App.modules.agents.domain.state import Analysis, AnalysisState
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

    def create(self, name="a1", owner="one@example.com", status="running", age=0):
        created = NOW - timedelta(minutes=age)
        analysis = Analysis(name, owner, status, AnalysisState(CLAIM), created, created)
        self.repository.create(analysis)
        return analysis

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
        self.assertEqual(self.repository.unfinished(), [("a1", "running"), ("a3", "finalizing")])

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
            self.assertEqual(db.execute("SELECT version_num FROM agents_schema_version").fetchall(), [("0001",)])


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
