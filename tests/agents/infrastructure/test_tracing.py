"""One trace from the request that saves a claim, through the outbox and the broker, to the work of the worker."""

from decimal import Decimal
from datetime import datetime, timezone

import psycopg

from App.modules.agents.application.access import Actor
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.relay_events import RelayEvents
from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.domain.decision import Review
from App.modules.agents.domain.events import ReviewRecorded
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
from App.modules.agents.infrastructure.messaging.consumer import Route
from App.modules.agents.infrastructure.messaging.topology import ANALYSIS
from App.modules.agents.infrastructure.persistence.connection import open_database
from App.modules.agents.infrastructure.persistence.postgres_analyses import PostgresAnalyses
from App.modules.agents.infrastructure.persistence.postgres_outbox import PostgresOutbox
from App.modules.agents.infrastructure.telemetry.metrics import Pipeline
from App.shared.infrastructure import telemetry
from tests.agents.broker import BrokerCase, wait_until
from tests.agents.database import DatabaseCase
from tests.agents.support import CLAIM, FakeModel, make_team
from tests.integration import integration
from tests.telemetry import SPANS, TelemetryCase, everything, points, total


def hexadecimal(number, width=32):
    return format(number, f"0{width}x")


@integration("RABBITMQ_TEST_URL")
class TracePropagationTests(DatabaseCase, BrokerCase, TelemetryCase):
    def setUp(self):
        super().setUp()
        self.repository = PostgresAnalyses(open_database(lambda: self.url, pooled=False))
        self.outbox = PostgresOutbox(open_database(lambda: self.url, pooled=False))
        self.relay = RelayEvents(self.outbox, self.publisher, lambda: 10)

    def stored_traces(self):
        with psycopg.connect(self.url) as db:
            return dict(db.execute("SELECT type, trace_context FROM outbox_events").fetchall())

    def test_the_request_the_relay_and_the_worker_are_one_trace(self):
        with telemetry.span("POST /claims", kind="server") as request:
            analysis = AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        trace_id = request.get_span_context().trace_id
        # The trace was saved with the event, in the transaction of the claim.
        self.assertRegex(self.stored_traces()["claim.submitted"], f"^00-{hexadecimal(trace_id)}-[0-9a-f]{{16}}-")

        workflow = LangGraphWorkflow(make_team(FakeModel()), checkpoints.open_checkpoints)
        self.consume(Route(ANALYSIS, RunAnalysis(self.repository, workflow)))
        self.assertEqual(self.relay(), 1)
        wait_until(lambda: self.repository.get(analysis.id).status == "awaiting_review", 60)
        wait_until(lambda: self.spans("process claims.analysis"))

        published, = self.spans("publish claim.submitted")
        processed, = self.spans("process claims.analysis")
        transactions = [span for span in self.spans("postgres transaction") if span.context.trace_id == trace_id]
        self.assertEqual({published.context.trace_id, processed.context.trace_id}, {trace_id})
        self.assertEqual(processed.parent.span_id, published.context.span_id)
        self.assertEqual(dict(processed.attributes), {
            "messaging.system": "rabbitmq", "messaging.destination.name": "claims.analysis", "event.type": "claim.submitted",
            "event.id": published.attributes["event.id"], "correlation_id": analysis.id, "attempt": 1})
        # The work of the worker on the database belongs to the same trace, below the event.
        self.assertTrue(any(span.parent and span.parent.span_id == processed.context.span_id for span in transactions))
        # The event that the worker wrote for the expert continues the trace, so the next relay does too.
        self.assertRegex(self.stored_traces()["review.required"], f"^00-{hexadecimal(trace_id)}-")
        self.assertEqual(self.relay(), 1)
        self.assertEqual(self.spans("publish review.required")[0].context.trace_id, trace_id)
        # Nothing of the claim is in any span.
        for span in self.spans():
            for private in ("car park", "050 123", "owner@example.com", "police"):
                self.assertNotIn(private, everything(span))

    def test_a_decision_starts_a_trace_of_its_own_with_the_same_correlation(self):
        """The expert decides in another request, so only the id of the analysis connects the two traces."""
        with telemetry.span("POST /claims", kind="server") as first:
            analysis = AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        self.assertTrue(self.repository.update(analysis.id, "awaiting_review", expected="running"))
        self.relay()
        review = Review("edit", "expert@example.com", datetime(2026, 6, 1, 12, tzinfo=timezone.utc), "Part of it", "approve",
                        Decimal("300.00"), "AZN")
        with telemetry.span("POST /analyses/{analysis_id}/decision", kind="server") as second:
            recorded = ReviewRecorded(aggregate_id=analysis.id, correlation_id=analysis.id, action="edit")
            self.assertTrue(self.repository.record_review(analysis.id, review, [recorded]))
        self.relay()
        published, = self.spans("publish review.recorded")
        self.assertEqual(published.context.trace_id, second.get_span_context().trace_id)
        self.assertNotEqual(published.context.trace_id, first.get_span_context().trace_id)
        self.assertEqual(published.attributes["correlation_id"], analysis.id)

    def test_an_event_without_a_stored_trace_starts_one(self):
        """Events written before the update, or by a process of the earlier version."""
        AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        with psycopg.connect(self.url) as db:
            db.execute("UPDATE outbox_events SET trace_context = NULL")
        SPANS.clear()
        seen = []
        self.consume(Route(ANALYSIS, lambda delivery: seen.append(telemetry.trace_ids())))
        self.assertEqual(self.relay(), 1)
        wait_until(lambda: seen)
        published, = self.spans("publish claim.submitted")
        self.assertIsNone(published.parent)
        self.assertEqual(seen[0][0], hexadecimal(published.context.trace_id))

    def test_the_trace_stays_with_an_event_through_its_retries(self):
        attempts = []

        def failing(delivery):
            attempts.append(telemetry.trace_ids()[0])
            raise ConnectionError("away")
        with telemetry.span("POST /claims", kind="server") as request:
            AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        retried = total("claims.events.processed", queue="claims.analysis", outcome="retry")
        dead = total("claims.events.processed", queue="claims.analysis", outcome="dead")
        self.consume(Route(ANALYSIS, failing))
        self.relay()
        wait_until(lambda: self.depths(ANALYSIS)["dead"] == 1, 30)
        self.assertEqual(set(attempts), {hexadecimal(request.get_span_context().trace_id)})
        self.assertEqual(len(attempts), 4)
        self.assertEqual((total("claims.events.processed", queue="claims.analysis", outcome="retry") - retried,
                          total("claims.events.processed", queue="claims.analysis", outcome="dead") - dead), (3, 1))
        failed = self.spans("process claims.analysis")
        self.assertEqual({span.attributes["error.type"] for span in failed}, {"ConnectionError"})
        self.assertEqual(sorted(span.attributes["attempt"] for span in failed), [1, 2, 3, 4])

    def test_the_numbers_of_the_pipeline_are_reported_as_metrics(self):
        AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        AnalyzeClaim(self.repository)(CLAIM, Actor("owner@example.com", False))
        self.relay.batch_size = lambda: 1
        self.relay()
        pipeline = Pipeline(self.outbox, self.broker.depths, lambda: 0)
        wait_until(lambda: self.depths(ANALYSIS)["ready"] == 1)
        pipeline.report()
        self.assertEqual(total("claims.outbox.waiting"), 1)
        self.assertEqual(total("claims.queue.messages", queue="claims.analysis", state="ready"), 1)
        self.assertEqual({(found["queue"], found["state"]) for found, _ in points("claims.queue.messages")},
                         {(queue, state) for queue in ("claims.analysis", "claims.finalization")
                          for state in ("ready", "retrying", "dead")})
        self.assertGreaterEqual(total("claims.outbox.lag"), 0)
        self.assertGreaterEqual(total("claims.events.published", **{"event.type": "claim.submitted", "outcome": "ok"}), 1)
