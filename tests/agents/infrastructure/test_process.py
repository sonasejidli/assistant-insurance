"""Messages, the loop of the relay, the sign of life, the metrics and the log lines. None of it needs a server."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pika

from App.modules.agents.application.ports import Rejected
from App.modules.agents.domain.events import Envelope
from App.modules.agents.domain.retry import RetryPolicy
from App.modules.agents.infrastructure import process, settings
from App.modules.agents.infrastructure.messaging import messages
from App.modules.agents.infrastructure.messaging.dead_letters import describe, queue_named
from App.modules.agents.infrastructure.messaging.topology import ANALYSIS, FINALIZATION
from App.modules.agents.infrastructure.telemetry.logs import JsonFormatter, correlation
from App.modules.agents.infrastructure.telemetry.metrics import Pipeline
from App.shared.application.errors import StorageFailure
from tests.agents.support import MemoryOutbox


EVENT = Envelope("e1", "review.recorded", 1, "a1", "c1", datetime(2026, 6, 1, 12, tzinfo=timezone.utc), {"action": "approve"})
POLICY = RetryPolicy((10, 60, 300), 0.2)


class MessageTests(unittest.TestCase):
    def test_an_event_survives_the_way_through_the_broker(self):
        body, properties = messages.encode(EVENT)
        self.assertEqual((properties.message_id, properties.type, properties.correlation_id, properties.delivery_mode,
                          properties.content_type, properties.headers), ("e1", "review.recorded", "c1", 2, "application/json",
                                                                         {"x-attempt": 1}))
        delivery = messages.decode(properties, body, POLICY)
        self.assertEqual((delivery.event, delivery.attempt, delivery.last, delivery.replayed), (EVENT, 1, False, False))

    def test_the_message_holds_ids_and_codes_only(self):
        body, _ = messages.encode(EVENT)
        self.assertEqual(json.loads(body), {"event_id": "e1", "type": "review.recorded", "version": 1, "aggregate_id": "a1",
                                            "correlation_id": "c1", "occurred_at": "2026-06-01T12:00:00Z",
                                            "payload": {"action": "approve"}})

    def test_the_attempt_comes_from_the_header(self):
        body, properties = messages.encode(EVENT)
        for header, expected in ((2, (2, False)), (4, (4, True)), (9, (9, True)), (0, (1, False)), ("3", (1, False)),
                                 (True, (1, False)), (None, (1, False))):
            properties.headers = {"x-attempt": header}
            delivery = messages.decode(properties, body, POLICY)
            self.assertEqual((delivery.attempt, delivery.last), expected, header)
        properties.headers = None
        self.assertEqual(messages.decode(properties, body, POLICY).attempt, 1)

    def test_what_cannot_be_read_is_refused(self):
        _, properties = messages.encode(EVENT)
        known = json.loads(messages.encode(EVENT)[0])
        for body, reason in ((b"not json", "invalid_message"), (b"[]", "invalid_message"), (b"\xff", "invalid_message"),
                             (json.dumps({**known, "event_id": None}).encode(), "invalid_message"),
                             (json.dumps({"type": "review.recorded"}).encode(), "invalid_message"),
                             (json.dumps({**known, "type": "claim.deleted"}).encode(), "unknown_event"),
                             (json.dumps({**known, "version": 2}).encode(), "unknown_event")):
            with self.subTest(body=body[:30]), self.assertRaisesRegex(Rejected, reason):
                messages.decode(properties, body, POLICY)

    def test_a_retry_counts_the_attempt_and_waits(self):
        _, properties = messages.encode(EVENT)
        properties.headers["x-replayed"] = True
        waiting = messages.retry(properties, 2, 61.4, "TimeoutError")
        self.assertEqual((waiting.headers, waiting.expiration), ({"x-attempt": 3, "x-last-error": "TimeoutError"}, "61400"))
        self.assertEqual((waiting.message_id, waiting.type, waiting.correlation_id, waiting.delivery_mode), ("e1", "review.recorded", "c1", 2))
        self.assertEqual(messages.retry(properties, 1, 0, "x").expiration, "1")

    def test_a_dead_letter_keeps_its_headers_and_says_why_it_died(self):
        _, properties = messages.encode(EVENT)
        properties.headers.update({"x-attempt": 4, "x-last-error": "TimeoutError", "tenant": "north"})
        buried = messages.dead(properties, "claims.finalization", "ConnectionError")
        self.assertEqual({name: buried.headers[name] for name in ("x-attempt", "x-last-error", "tenant", "x-failure-reason", "x-source-queue")},
                         {"x-attempt": 4, "x-last-error": "TimeoutError", "tenant": "north", "x-failure-reason": "ConnectionError",
                          "x-source-queue": "claims.finalization"})
        self.assertRegex(buried.headers["x-failed-at"], r"^20\d\d-\d\d-\d\dT")
        self.assertIsNone(buried.expiration)
        shown = describe(buried, messages.encode(EVENT)[0])
        self.assertEqual((shown["event_id"], shown["type"], shown["reason"], shown["attempts"], shown["source_queue"], shown["event"]["aggregate_id"]),
                         ("e1", "review.recorded", "ConnectionError", 4, "claims.finalization", "a1"))

    def test_a_dead_letter_of_the_broker_is_described_by_what_the_broker_noted(self):
        properties = pika.BasicProperties(message_id="e1", headers={"x-death": [{"reason": "delivery_limit", "queue": "claims.analysis"}]})
        shown = describe(properties, b"not json")
        self.assertEqual((shown["reason"], shown["source_queue"], shown["event"], shown["headers"]), ("delivery_limit", "claims.analysis", None, {}))

    def test_a_replay_is_a_first_attempt_without_the_marks_of_the_failure(self):
        _, properties = messages.encode(EVENT)
        buried = messages.dead(messages.retry(properties, 3, 300, "TimeoutError"), "claims.finalization", "TimeoutError")
        buried.headers.update({"tenant": "north", "x-death": [{"reason": "expired"}], "x-delivery-count": 3})
        again = messages.replay(buried)
        self.assertEqual((again.headers, again.expiration, again.message_id), ({"x-attempt": 1, "x-replayed": True, "tenant": "north"}, None, "e1"))
        self.assertTrue(messages.decode(again, messages.encode(EVENT)[0], POLICY).replayed)

    def test_queues_are_found_by_their_short_name(self):
        self.assertEqual((queue_named("analysis"), queue_named("finalization")), (ANALYSIS, FINALIZATION))
        self.assertEqual((ANALYSIS.name, ANALYSIS.event, ANALYSIS.retry(2), ANALYSIS.dead),
                         ("claims.analysis", "claim.submitted", "claims.analysis.retry.2", "claims.analysis.dead"))


class RelayLoopTests(unittest.TestCase):
    def loop(self, results, **parts):
        """A loop whose relay returns or raises the given results in turn, and stops after the last one."""
        self.waits, self.beats = [], 0

        def relay():
            result = results.pop(0)
            if not results:
                loop.stop()
            if isinstance(result, Exception):
                raise result
            return result

        def beat():
            self.beats += 1
        loop = process.RelayLoop(relay, poll=lambda: 0.5, beat=beat, **parts)
        loop.stopping.wait = lambda seconds: self.waits.append(seconds)
        return loop

    def test_it_polls_only_when_there_was_nothing_to_publish(self):
        self.loop([3, 2, 0, 1, 0]).run()
        self.assertEqual((self.waits, self.beats), ([0.5, 0.5], 5))

    def test_a_failure_makes_it_wait_longer_each_time_and_never_stop(self):
        loop = self.loop([StorageFailure("x"), ConnectionError(), OSError(), 1, StorageFailure("x"), 0])
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            loop.run()
        self.assertEqual((self.waits, self.beats), ([1, 2, 4, 1, 0.5], 2))
        self.assertIn("StorageFailure", logs.output[0])

    def test_it_closes_the_broker_connection_at_the_end(self):
        closed = []
        self.loop([0], close=lambda: closed.append(True)).run()
        self.assertEqual(closed, [True])

    def test_a_report_that_fails_counts_as_a_failure_of_the_pass(self):
        def report():
            raise ConnectionError()
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.loop([1, 0], report=report).run()
        self.assertEqual(self.beats, 0)


class HeartbeatTests(unittest.TestCase):
    def test_the_age_tells_whether_the_process_works(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alive"
            heartbeat = process.Heartbeat(lambda: path)
            self.assertIsNone(heartbeat.age())
            heartbeat.beat()
            self.assertLess(heartbeat.age(), 5)
            os.utime(path, (0, 0))
            heartbeat.beat()  # too soon after the last one to touch the file again
            self.assertGreater(heartbeat.age(), 1000)
            heartbeat.last = 0.0
            heartbeat.beat()
            self.assertLess(heartbeat.age(), 5)

    def test_the_file_is_configurable(self):
        with patch.dict(os.environ, {"WORKER_HEARTBEAT_FILE": "/run/x.alive"}):
            self.assertEqual(settings.heartbeat_file(), Path("/run/x.alive"))
        with patch.dict(os.environ, {"WORKER_HEARTBEAT_FILE": ""}):
            self.assertEqual(settings.heartbeat_file().name, "claims-worker.alive")


class SettingsTests(unittest.TestCase):
    ENABLED = {"AGENTS_ENABLED": "1", "RABBITMQ_URL": "amqp://user:secret@rabbitmq:5672/%2F"}

    def test_defaults(self):
        with patch.dict(os.environ, self.ENABLED):
            for name in ("EVENT_RETRY_DELAYS_SECONDS", "EVENT_RETRY_JITTER", "OUTBOX_POLL_MS", "OUTBOX_BATCH", "BREAKER_FAILURES",
                         "BREAKER_COOLDOWN_SECONDS", "AGENT_DB_STATEMENT_TIMEOUT_MS", "WORKER_SHUTDOWN_SECONDS"):
                os.environ.pop(name, None)
            settings.check_events()
            self.assertEqual(settings.retry_policy(), RetryPolicy((10, 60, 300), 0.2))
            self.assertEqual((settings.retry_policy().max_attempts, settings.outbox_poll_seconds(), settings.outbox_batch(),
                              settings.breaker_failures(), settings.breaker_cooldown_seconds(), settings.statement_timeout_ms(),
                              settings.shutdown_seconds()), (4, 1.0, 50, 5, 30.0, 30_000, 120.0))

    def test_a_worker_takes_both_queues_and_as_many_events_as_it_has_threads_unless_told_otherwise(self):
        with patch.dict(os.environ, {**self.ENABLED, "AGENT_WORKERS": "3"}):
            for name in ("WORKER_QUEUES", "EVENT_PREFETCH", "DB_POOL_SIZE", "DATABASE_READ_URL", "DATABASE_READ_MAX_LAG_SECONDS"):
                os.environ.pop(name, None)
            self.assertEqual((settings.queues(), settings.prefetch(), settings.db_pool_size(), settings.database_read_url(),
                              settings.read_max_lag_seconds()), (("analysis", "finalization"), 3, 4, "", 2.0))
            with patch.dict(os.environ, {"WORKER_QUEUES": " finalization ", "EVENT_PREFETCH": "8", "DB_POOL_SIZE": "2",
                                         "DATABASE_READ_MAX_LAG_SECONDS": "0.5"}):
                self.assertEqual((settings.queues(), settings.prefetch(), settings.db_pool_size(), settings.read_max_lag_seconds()),
                                 (("finalization",), 8, 2, 0.5))

    def test_wrong_scaling_settings_are_refused_before_any_work_starts(self):
        for changes in ({"WORKER_QUEUES": "documents"}, {"WORKER_QUEUES": ","}, {"EVENT_PREFETCH": "0"}, {"DB_POOL_SIZE": "-1"},
                        {"DB_POOL_SIZE": "many"}, {"DATABASE_READ_MAX_LAG_SECONDS": "-1"}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**self.ENABLED, **changes}), self.assertRaises(ValueError):
                settings.check_events()

    def test_the_attempts_follow_from_the_list_of_waits(self):
        with patch.dict(os.environ, {"EVENT_RETRY_DELAYS_SECONDS": "0.5, 2", "EVENT_RETRY_JITTER": "0"}):
            self.assertEqual((settings.retry_policy(), settings.retry_policy().max_attempts), (RetryPolicy((0.5, 2.0), 0.0), 3))

    def test_wrong_settings_are_refused_before_any_work_starts(self):
        for changes in ({"AGENTS_ENABLED": "0"}, {"RABBITMQ_URL": ""}, {"EVENT_RETRY_DELAYS_SECONDS": "10,-1"},
                        {"EVENT_RETRY_DELAYS_SECONDS": "soon"}, {"EVENT_RETRY_JITTER": "1"}, {"OUTBOX_BATCH": "0"},
                        {"BREAKER_FAILURES": "0"}, {"AGENT_WORKERS": "0"}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**self.ENABLED, **changes}), self.assertRaises(ValueError) as raised:
                settings.check_events()
            self.assertNotIn("secret", str(raised.exception))


class MetricsTests(unittest.TestCase):
    DEPTHS = {"claims.analysis": {"ready": 3, "retrying": 2, "dead": 1}, "claims.finalization": {"ready": 1, "retrying": 0, "dead": 4}}

    def test_the_status_adds_up_what_waits_where(self):
        pipeline = Pipeline(MemoryOutbox(EVENT, EVENT), lambda: self.DEPTHS, lambda: 60)
        self.assertEqual(pipeline.status(), {"outbox_waiting": 2, "outbox_lag_seconds": 0.0, "queue_depth": 4, "retry_count": 2,
                                             "dlq_size": 5, "queues": self.DEPTHS})

    def test_the_numbers_are_logged_once_per_interval(self):
        interval = [60.0]
        pipeline = Pipeline(MemoryOutbox(), lambda: self.DEPTHS, lambda: interval[0])
        with self.assertNoLogs("App.modules.agents", "INFO"):
            pipeline.report()
        interval[0] = 0.0
        with self.assertLogs("App.modules.agents", "INFO") as logs:
            pipeline.report()
        self.assertEqual(json.loads(logs.records[0].getMessage().removeprefix("event_metrics "))["dlq_size"], 5)

    def test_numbers_that_cannot_be_read_do_not_stop_the_relay(self):
        def unreachable():
            raise ConnectionError("amqp://user:secret@rabbitmq")
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            Pipeline(MemoryOutbox(), unreachable, lambda: 0.0).report()
        self.assertNotIn("secret", str(logs.output))


class LogLineTests(unittest.TestCase):
    def line(self, message, *args, **more):
        record = logging.LogRecord("App.modules.agents.x", logging.INFO, __file__, 1, message, args, more.get("exc_info"))
        return json.loads(JsonFormatter().format(record))

    def test_every_line_is_json_with_the_id_of_the_claim_in_work(self):
        self.assertIsNone(self.line("ready")["correlation_id"])
        token = correlation.set("c1")
        try:
            line = self.line("agent_step %s", '{"agent": "claims"}')
        finally:
            correlation.reset(token)
        self.assertEqual((line["correlation_id"], line["message"], line["level"], line["logger"]),
                         ("c1", 'agent_step {"agent": "claims"}', "INFO", "App.modules.agents.x"))
        self.assertRegex(line["time"], r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00$")

    def test_an_error_is_named_by_its_type_only(self):
        try:
            raise ConnectionError("amqp://user:secret@rabbitmq and the text of a claim")
        except ConnectionError:
            import sys
            line = self.line("failed", exc_info=sys.exc_info())
        self.assertEqual(line["error"], "ConnectionError")
        self.assertNotIn("secret", json.dumps(line))


if __name__ == "__main__":
    unittest.main()
