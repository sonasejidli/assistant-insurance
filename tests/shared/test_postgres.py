"""The pooled connections of a process, and the choice between the primary and a replica."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql

from App.shared.infrastructure.postgres import CHECK_SECONDS, RETRY_SECONDS, Database, parameters, position
from tests.integration import integration


UNREACHABLE = "postgresql://user:secret@127.0.0.1:1/none"


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def pass_check(self, seconds=CHECK_SECONDS):
        self.now += seconds


class FakeServer:
    """Answers the two questions that compare a replica with its primary."""

    def __init__(self, answer):
        self.answer = answer
        self.asked = 0
        self.traced = []

    @contextmanager
    def connection(self, timeout=None, *, traced=True):
        server = self
        server.traced.append(traced)

        class Result:
            def fetchone(self):
                return server.answer()

        class Connection:
            def execute(self, statement):
                server.asked += 1
                return Result()
        yield Connection()


def lsn(number):
    return f"0/{number:X}"


class FreshnessTests(unittest.TestCase):
    """How far behind a replica is, judged from positions in the log and without any clock of the servers."""

    def setUp(self):
        self.clock, self.head, self.replayed, self.recovering = Clock(), 1000, 1000, True
        self.database = Database(lambda: "primary", replica=lambda: "replica", max_lag_seconds=lambda: 2.0, clock=self.clock)
        self.primary = self.database.primary = FakeServer(lambda: (lsn(self.head),))
        self.replica = self.database.replica = FakeServer(lambda: (self.recovering, lsn(self.replayed)))

    def step(self, head=None, replayed=None):
        self.clock.pass_check()
        self.head = head if head is not None else self.head
        self.replayed = replayed if replayed is not None else self.replayed
        return self.database.replica_usable()

    def test_without_a_replica_nothing_is_asked(self):
        database = Database(lambda: "primary")
        self.assertFalse(database.replica_usable())

    def test_a_replica_that_has_everything_is_used(self):
        self.assertTrue(self.database.replica_usable())
        self.assertEqual(self.database.staleness, 0.0)

    def test_the_comparison_itself_leaves_no_spans(self):
        """It runs every second in every process, and would bury the traces of real work."""
        self.assertTrue(self.database.replica_usable())
        self.assertEqual((self.primary.traced, self.replica.traced), ([False], [False]))

    def test_the_answer_is_kept_between_two_checks(self):
        self.database.replica_usable()
        self.clock.now += CHECK_SECONDS / 2
        self.replayed = 0
        self.assertTrue(self.database.replica_usable())
        self.assertEqual((self.primary.asked, self.replica.asked), (1, 1))

    def test_a_replica_that_keeps_up_stays_in_use_while_the_primary_changes(self):
        self.assertTrue(self.database.replica_usable())
        self.assertTrue(self.step(head=2000, replayed=2000))
        # It reached what the primary had a second ago, so it is one second old.
        self.assertTrue(self.step(head=3000, replayed=2000))
        self.assertAlmostEqual(self.database.staleness or 0, CHECK_SECONDS)

    def test_a_replica_that_falls_behind_is_left_and_taken_back_when_it_caught_up(self):
        self.assertTrue(self.database.replica_usable())
        with self.assertLogs("App.shared", "WARNING") as logs:
            self.assertTrue(self.step(head=2000))     # one second behind
            self.assertTrue(self.step(head=3000))     # two seconds, the limit
            self.assertFalse(self.step(head=4000))    # three
        self.assertEqual(len(logs.output), 1)
        with self.assertLogs("App.shared", "INFO"):
            self.assertTrue(self.step(replayed=4000))

    def test_a_replica_that_lost_its_primary_grows_old_although_nothing_arrives(self):
        self.assertTrue(self.database.replica_usable())
        self.assertTrue(self.step(head=2000))
        self.assertTrue(self.step(head=2000))
        with self.assertLogs("App.shared", "WARNING"):
            self.assertFalse(self.step(head=2000))  # the primary went on once, and the replica never followed

    def test_a_replica_that_is_behind_from_the_start_is_not_used_until_it_is_known_to_be_fresh(self):
        self.replayed = 10
        self.assertFalse(self.database.replica_usable())
        self.assertIsNone(self.database.staleness)
        self.assertTrue(self.step(replayed=1000))

    def test_a_server_that_takes_changes_itself_is_as_fresh_as_can_be(self):
        self.recovering, self.replayed = False, 0
        self.assertTrue(self.database.replica_usable())

    def test_a_replica_that_cannot_be_asked_is_left(self):
        self.assertTrue(self.database.replica_usable())

        def broken():
            raise psycopg.OperationalError("connection to postgresql://user:secret@host failed")
        self.replica.answer = broken
        with self.assertLogs("App.shared", "WARNING") as logs:
            self.assertFalse(self.step())
        self.assertNotIn("secret", "".join(logs.output))
        # It is not asked again at once, and it is taken back when it answers.
        self.replica.answer = lambda: (True, lsn(self.replayed))
        asked = self.replica.asked
        self.assertFalse(self.step())
        self.assertEqual(self.replica.asked, asked)
        self.clock.pass_check(RETRY_SECONDS)
        self.assertTrue(self.database.replica_usable())

    def test_positions_are_compared_as_numbers(self):
        self.assertLess(position("0/FFFFFFFF"), position("1/0"))
        self.assertEqual(position("2/A"), (2 << 32) + 10)


class ParameterTests(unittest.TestCase):
    def test_options_of_the_address_are_kept_beside_the_time_limit(self):
        values = parameters("postgresql://u:p@h/d?options=-csearch_path%3Dabc", 500)
        self.assertEqual(values["options"], "-csearch_path=abc -c statement_timeout=500")
        self.assertEqual(values["connect_timeout"], 5)
        self.assertNotIn("options", parameters("postgresql://u:p@h/d"))


class SchemaCase(unittest.TestCase):
    """One table in a schema of its own."""

    variable = "DATABASE_TEST_URL"

    def setUp(self):
        # The pool reports every failed attempt to connect, also long after the test that wanted one.
        pool_log = logging.getLogger("psycopg.pool")
        self.addCleanup(pool_log.setLevel, pool_log.level)
        pool_log.setLevel(logging.ERROR)
        self.server, self.schema = os.environ[self.variable], f"test_{uuid4().hex}"
        with psycopg.connect(self.server, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
            db.execute(sql.SQL("CREATE TABLE {}.notes (text text PRIMARY KEY)").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop)
        self.url = self.within(self.server)

    def within(self, server):
        return f"{server}{'&' if '?' in server else '?'}options=-csearch_path%3D{self.schema}"

    def drop(self):
        with psycopg.connect(self.server, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def database(self, **options):
        database = Database(lambda: self.url, **{"pool_size": lambda: 3, **options})
        self.addCleanup(database.close)
        return database

    @staticmethod
    def notes(db):
        return [row[0] for row in db.execute("SELECT text FROM notes ORDER BY text").fetchall()]


@integration("DATABASE_TEST_URL")
class PoolTests(SchemaCase):
    def test_a_transaction_is_committed_and_an_exception_rolls_it_back(self):
        database = self.database()
        with database.transaction() as db:
            db.execute("INSERT INTO notes VALUES ('kept')")
        with self.assertRaises(RuntimeError), database.transaction() as db:
            db.execute("INSERT INTO notes VALUES ('lost')")
            raise RuntimeError("stop")
        with database.transaction() as db:
            self.assertEqual(self.notes(db), ["kept"])

    def test_connections_are_used_again(self):
        database = self.database()
        seen = set()
        for _ in range(10):
            with database.transaction() as db:
                seen.add(db.execute("SELECT pg_backend_pid()").fetchone())
        self.assertLessEqual(len(seen), 2)  # the one that stays open, and one more if the first request came before it

    def test_no_more_connections_than_the_size_however_many_ask(self):
        database = self.database(pool_size=lambda: 2)

        def work(_):
            with database.transaction() as db:
                return db.execute("SELECT pg_backend_pid(), pg_sleep(0.05)").fetchone()[0]
        with ThreadPoolExecutor(8) as pool:
            pids = set(pool.map(work, range(24)))
        self.assertLessEqual(len(pids), 2)

    def test_a_connection_that_the_server_dropped_is_replaced(self):
        """What a restart or a failover of the server does to the connections that wait in the pool."""
        database = self.database()
        with database.transaction() as db:
            first = db.execute("SELECT pg_backend_pid()").fetchone()[0]
        with psycopg.connect(self.server, autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (first,))
        with database.transaction() as db:
            self.assertNotEqual(db.execute("SELECT pg_backend_pid()").fetchone()[0], first)

    def test_the_time_limit_applies_to_pooled_connections(self):
        database = self.database(statement_timeout_ms=lambda: 150)
        with self.assertRaises(psycopg.errors.QueryCanceled), database.transaction() as db:
            db.execute("SELECT pg_sleep(2)")
        with database.transaction() as db:  # the pool still works
            self.assertEqual(self.notes(db), [])

    def test_a_dedicated_connection_is_not_one_of_the_pool(self):
        database = self.database(pool_size=lambda: 1)
        with database.dedicated(autocommit=True) as own, database.transaction() as db:
            self.assertNotEqual(own.execute("SELECT pg_backend_pid()").fetchone(), db.execute("SELECT pg_backend_pid()").fetchone())

    def test_without_a_pool_every_transaction_has_its_own_connection(self):
        database = self.database(pool_size=lambda: 0)
        pids = set()
        for _ in range(2):
            with database.transaction() as db:
                pids.add(db.execute("SELECT pg_backend_pid()").fetchone())
        self.assertEqual(len(pids), 2)

    def test_closing_gives_every_connection_back_to_the_server(self):
        database = self.database()
        with database.transaction() as db:
            pid = db.execute("SELECT pg_backend_pid()").fetchone()[0]
        database.close()
        with psycopg.connect(self.server, autocommit=True) as admin:
            self.assertIsNone(admin.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s", (pid,)).fetchone())

    def test_ready_says_whether_the_primary_answers(self):
        self.assertTrue(self.database().ready())
        away = Database(lambda: UNREACHABLE, pool_size=lambda: 2)
        self.addCleanup(away.close)
        with self.assertLogs("App.shared", "WARNING") as logs:
            self.assertFalse(away.ready(timeout=1))
        self.assertNotIn("secret", "".join(logs.output))

    def test_a_read_without_a_replica_uses_the_primary(self):
        database = self.database()
        with database.transaction() as db:
            db.execute("INSERT INTO notes VALUES ('a')")
        self.assertEqual(database.read(self.notes), ["a"])
        self.assertEqual((database.primary_reads, database.replica_reads), (1, 0))

    def test_a_read_falls_back_to_the_primary_when_the_replica_is_away(self):
        database = self.database(replica=lambda: UNREACHABLE, max_lag_seconds=lambda: 5.0)
        with database.transaction() as db:
            db.execute("INSERT INTO notes VALUES ('a')")
        self.assertEqual(database.read(self.notes), ["a"])
        self.assertEqual((database.primary_reads, database.replica_reads), (1, 0))

    def test_a_read_that_fails_on_the_replica_runs_again_on_the_primary(self):
        other = f"other_{uuid4().hex}"
        with psycopg.connect(self.server, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(other)))
            db.execute(sql.SQL("CREATE TABLE {}.notes (text text PRIMARY KEY)").format(sql.Identifier(other)))
            db.execute(sql.SQL("INSERT INTO {}.notes VALUES ('replica')").format(sql.Identifier(other)))
        self.addCleanup(lambda: psycopg.connect(self.server, autocommit=True).execute(
            sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(other))).connection.close())
        elsewhere = f"{self.server}{'&' if '?' in self.server else '?'}options=-csearch_path%3D{other}"
        database = self.database(replica=lambda: elsewhere, max_lag_seconds=lambda: 5.0)
        with database.transaction() as db:
            db.execute("INSERT INTO notes VALUES ('primary')")
        # The second address takes changes itself, so it counts as fresh and is read.
        self.assertEqual(database.read(self.notes), ["replica"])
        calls = []

        def cancelled_once(db):
            calls.append(db)
            if len(calls) == 1:
                raise psycopg.errors.SerializationFailure("canceling statement due to conflict with recovery")
            return self.notes(db)
        with self.assertLogs("App.shared", "WARNING"):
            self.assertEqual(database.read(cancelled_once), ["primary"])
        self.assertEqual(database.read(self.notes), ["primary"])  # the replica stays out until the next check


@integration("REPLICATION_REPLICA_TEST_URL")
class ReplicaTests(SchemaCase):
    """Against a primary and a replica that follows it by streaming replication."""

    variable = "REPLICATION_PRIMARY_TEST_URL"

    def setUp(self):
        super().setUp()
        self.replica_server = os.environ["REPLICATION_REPLICA_TEST_URL"]
        self.addCleanup(self.replay, "resume")
        self.database_ = self.database(replica=lambda: self.within(self.replica_server), max_lag_seconds=lambda: 1.0)

    def replay(self, action):
        with psycopg.connect(self.replica_server, autocommit=True) as db:
            db.execute(f"SELECT pg_wal_replay_{action}()")  # pause or resume

    def recovering(self, db):
        return db.execute("SELECT pg_is_in_recovery()").fetchone()[0], self.notes(db)

    def add(self, text):
        with self.database_.transaction() as db:
            db.execute("INSERT INTO notes VALUES (%s)", (text,))

    def eventually(self, check, seconds=10):
        from time import monotonic, sleep
        deadline, result = monotonic() + seconds, None
        while monotonic() < deadline:
            result = self.database_.read(self.recovering)
            if check(result):
                return result
            sleep(0.2)
        self.fail(f"last read: {result}")

    def test_reads_come_from_the_replica_and_show_what_the_primary_wrote(self):
        self.add("a")
        self.assertEqual(self.eventually(lambda result: result == (True, ["a"])), (True, ["a"]))
        self.assertGreater(self.database_.replica_reads, 0)

    def test_changes_never_go_to_the_replica(self):
        with self.database_.transaction() as db:
            self.assertFalse(db.execute("SELECT pg_is_in_recovery()").fetchone()[0])

    def test_a_replica_that_stopped_following_is_left_within_the_limit_and_taken_back_later(self):
        self.add("a")
        self.eventually(lambda result: result == (True, ["a"]))
        self.replay("pause")
        self.add("b")
        with self.assertLogs("App.shared", "WARNING"):
            # At most the limit of one second plus one check later, reads see the new row, from the primary.
            self.assertEqual(self.eventually(lambda result: result[1] == ["a", "b"], seconds=4), (False, ["a", "b"]))
        self.assertIsNotNone(self.database_.staleness)
        self.replay("resume")
        with self.assertLogs("App.shared", "INFO"):
            self.eventually(lambda result: result == (True, ["a", "b"]))
