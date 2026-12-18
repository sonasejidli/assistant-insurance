"""What the worker does with an event, also when it arrives twice or keeps failing, and how the relay publishes."""

from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from App.modules.agents.application.access import Actor
from App.modules.agents.application.ports import Receipt, Rejected, Unavailable
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision, DecisionCommand
from App.modules.agents.application.use_cases.finish_decision import FinishDecision
from App.modules.agents.application.use_cases.relay_events import RelayEvents
from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.domain.events import ClaimSubmitted, Delivery, Envelope, ReviewRecorded, envelope
from App.modules.agents.domain.state import Job
from tests.agents.support import CLAIM, FakeModel, FakePublisher, MemoryAnalyses, MemoryOutbox, make_team, make_workflow, replies


OWNER, EXPERT = Actor("owner@example.com", False), Actor("expert@example.com", True)


class HandlerCase(unittest.TestCase):
    def setUp(self):
        self.start()

    def start(self, answers=None):
        self.model = FakeModel(answers)
        self.repository = MemoryAnalyses()
        self.workflow = make_workflow(make_team(self.model))
        self.run_analysis = RunAnalysis(self.repository, self.workflow)
        self.finish = FinishDecision(self.repository, self.workflow)

    def submit(self):
        """Return the id of a new analysis and the event that asks for it."""
        analysis = AnalyzeClaim(self.repository)(CLAIM, OWNER)
        return analysis.id, self.repository.outbox.pop()

    def decide(self, analysis_id, action="approve", comment=""):
        ApproveDecision(self.repository)(DecisionCommand(analysis_id, action, comment), EXPERT)
        return self.repository.outbox.pop()

    def analysis(self, analysis_id):
        return self.repository.get(analysis_id)

    def types(self):
        return [event.type for event in self.repository.events]


class SubmissionTests(HandlerCase):
    def test_a_claim_is_saved_with_its_event_and_waits_for_a_worker(self):
        analysis_id, event = self.submit()
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.job, self.model.requests), ("running", Job("pending", 0), []))
        self.assertEqual((event.type, event.version, event.aggregate_id, event.correlation_id, event.payload),
                         ("claim.submitted", 1, analysis_id, analysis_id, {}))


class RunAnalysisTests(HandlerCase):
    def test_the_agents_run_and_the_expert_is_asked(self):
        analysis_id, event = self.submit()
        self.run_analysis(Delivery(event))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.job), ("awaiting_review", Job("succeeded", 1)))
        self.assertEqual(stored.state.recommendation.outcome, "approve")
        self.assertEqual(self.types(), ["claim.submitted", "review.required"])
        self.assertEqual(self.repository.events[-1].correlation_id, event.correlation_id)
        self.assertTrue(self.repository.processed(Receipt("analysis", event.event_id)))

    def test_a_second_delivery_changes_nothing(self):
        analysis_id, event = self.submit()
        self.run_analysis(Delivery(event))
        before, calls = self.analysis(analysis_id), len(self.model.requests)
        self.run_analysis(Delivery(event))
        self.run_analysis(Delivery(event, attempt=3))
        self.assertEqual((self.analysis(analysis_id), len(self.model.requests)), (before, calls))
        self.assertEqual(self.types(), ["claim.submitted", "review.required"])

    def test_a_copy_of_the_event_with_another_id_changes_nothing_either(self):
        analysis_id, event = self.submit()
        self.run_analysis(Delivery(event))
        copy = envelope(ClaimSubmitted(aggregate_id=analysis_id, correlation_id=analysis_id))
        self.run_analysis(Delivery(copy))
        self.assertEqual(self.types(), ["claim.submitted", "review.required"])
        self.assertEqual(len(self.model.requests), 5)

    def test_an_unavailable_service_keeps_the_progress_for_the_next_attempt(self):
        self.start({**replies(), "QuestionsOutput": [Unavailable("model", 30), replies()["QuestionsOutput"]]})
        analysis_id, event = self.submit()
        with self.assertRaises(Unavailable) as raised:
            self.run_analysis(Delivery(event))
        self.assertEqual(raised.exception.retry_after, 30)
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.job, stored.error), ("running", Job("pending", 1), None))
        self.assertEqual(self.types(), ["claim.submitted"])
        self.assertFalse(self.repository.processed(Receipt("analysis", event.event_id)))
        self.model.requests.clear()

        self.run_analysis(Delivery(event, attempt=2))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.job), ("awaiting_review", Job("succeeded", 2)))
        # The claims and policy agents had finished and did not run again.
        self.assertEqual(self.model.names, ["QuestionsOutput", "LegalOutput", "RisksOutput"])
        self.assertEqual([(step.agent, step.status) for step in stored.state.steps],
                         [(name, "completed") for name in ("claims", "policy", "legal", "risk")])

    def test_the_last_attempt_goes_to_the_expert_without_the_missing_finding(self):
        self.start({**replies(), "QuestionsOutput": Unavailable("model")})
        analysis_id, event = self.submit()
        for attempt in (1, 2, 3):
            with self.assertRaises(Unavailable):
                self.run_analysis(Delivery(event, attempt=attempt))
        self.run_analysis(Delivery(event, attempt=4, last=True))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.job), ("awaiting_review", Job("succeeded", 4)))
        self.assertEqual((stored.state.failed, stored.state.recommendation.reasons), (("legal",), ("legal_agent_failed",)))
        # Each agent that finished ran once, over all four attempts.
        self.assertEqual(self.model.names.count("ClaimsOutput"), 1)
        self.assertEqual(self.model.names.count("PolicyOutput"), 1)

    def test_a_failure_that_no_attempt_can_cure_is_not_repeated_by_the_agents(self):
        self.start({**replies(), "PolicyOutput": ValueError("claim text")})
        analysis_id, event = self.submit()
        self.run_analysis(Delivery(event))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.state.failed), ("awaiting_review", ("policy",)))

    def test_a_broken_workflow_fails_the_analysis_after_the_last_attempt(self):
        analysis_id, event = self.submit()
        with patch.object(self.workflow, "run", side_effect=ConnectionError("claim text")):
            with self.assertRaises(ConnectionError):
                self.run_analysis(Delivery(event))
            self.assertEqual((self.analysis(analysis_id).status, self.analysis(analysis_id).job), ("running", Job("pending", 1)))
            with self.assertLogs("App.modules.agents", "ERROR") as logs, self.assertRaises(Rejected) as raised:
                self.run_analysis(Delivery(event, attempt=4, last=True))
        self.assertEqual(str(raised.exception), "ConnectionError")
        self.assertNotIn("claim text", str(logs.output))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.error, stored.job), ("failed", "ConnectionError", Job("failed", 4)))
        failed = self.repository.events[-1]
        self.assertEqual((failed.type, failed.payload), ("analysis.failed", {"stage": "analysis", "reason": "ConnectionError"}))

    def test_a_failed_analysis_starts_again_only_when_an_operator_replays_its_event(self):
        analysis_id, event = self.submit()
        with patch.object(self.workflow, "run", side_effect=ConnectionError), self.assertLogs("App.modules.agents", "ERROR"), \
                self.assertRaises(Rejected):
            self.run_analysis(Delivery(event, attempt=4, last=True))
        with self.assertRaisesRegex(Rejected, "analysis_failed"):
            self.run_analysis(Delivery(event))
        self.assertEqual(self.analysis(analysis_id).status, "failed")
        self.run_analysis(Delivery(event, replayed=True))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.error, stored.job), ("awaiting_review", None, Job("succeeded", 1)))

    def test_an_event_without_its_analysis_is_refused(self):
        event = envelope(ClaimSubmitted(aggregate_id="missing", correlation_id="missing"))
        with self.assertRaisesRegex(Rejected, "analysis_not_found"):
            self.run_analysis(Delivery(event))

    def test_work_that_another_process_holds_is_tried_again_later(self):
        analysis_id, event = self.submit()
        with patch.object(self.repository, "lock") as lock:
            lock.return_value.__enter__.return_value = False
            with self.assertRaises(Unavailable):
                self.run_analysis(Delivery(event, attempt=4, last=True))
        self.assertEqual((self.analysis(analysis_id).status, self.model.requests), ("running", []))


class FinishDecisionTests(HandlerCase):
    def waiting(self):
        analysis_id, event = self.submit()
        self.run_analysis(Delivery(event))
        self.repository.outbox.clear()
        return analysis_id

    def test_the_decision_takes_effect_and_the_progress_is_deleted(self):
        analysis_id = self.waiting()
        event = self.decide(analysis_id)
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.state.decision, stored.job), ("finalizing", None, Job("pending", 0)))
        self.assertEqual((event.type, event.payload, event.correlation_id), ("review.recorded", {"action": "approve"}, analysis_id))
        with patch.object(self.workflow, "forget", wraps=self.workflow.forget) as forget:
            self.finish(Delivery(event))
        forget.assert_called_once_with(analysis_id)
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.state.decision.outcome, stored.job), ("completed", "approve", Job("succeeded", 1)))
        final = self.repository.events[-1]
        self.assertEqual((final.type, final.payload), ("decision.finalized", {"status": "completed"}))
        self.assertTrue(self.repository.processed(Receipt("finalization", event.event_id)))

    def test_a_rejection_closes_the_case_without_a_decision(self):
        analysis_id = self.waiting()
        self.finish(Delivery(self.decide(analysis_id, "reject", "Wrong contract")))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.state.decision), ("rejected", None))
        self.assertEqual(self.repository.events[-1].payload, {"status": "rejected"})

    def test_a_second_delivery_changes_nothing_but_deletes_leftover_progress(self):
        analysis_id = self.waiting()
        event = self.decide(analysis_id)
        self.finish(Delivery(event))
        before, count = self.analysis(analysis_id), len(self.repository.events)
        with patch.object(self.workflow, "resume") as resume, patch.object(self.workflow, "forget") as forget:
            self.finish(Delivery(event))
        resume.assert_not_called()
        forget.assert_called_once_with(analysis_id)
        self.assertEqual((self.analysis(analysis_id), len(self.repository.events)), (before, count))

    def test_a_failure_never_loses_the_decision(self):
        analysis_id = self.waiting()
        event = self.decide(analysis_id, "approve", "Checked")
        with patch.object(self.workflow, "resume", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                self.finish(Delivery(event))
            self.assertEqual(self.analysis(analysis_id).job, Job("pending", 1))
            with self.assertLogs("App.modules.agents", "ERROR"), self.assertRaises(Rejected):
                self.finish(Delivery(event, attempt=4, last=True))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.error, stored.job), ("finalizing", "ConnectionError", Job("failed", 4)))
        self.assertEqual((stored.state.review.reviewer, stored.state.review.comment), ("expert@example.com", "Checked"))
        self.assertEqual(self.repository.events[-1].payload, {"stage": "finalization", "reason": "ConnectionError"})
        # Nobody can decide a second time, and replaying the event completes the first decision.
        with self.assertRaises(Exception):
            self.decide(analysis_id, "reject", "No")
        self.finish(Delivery(event, replayed=True))
        stored = self.analysis(analysis_id)
        self.assertEqual((stored.status, stored.error, stored.state.decision.outcome), ("completed", None, "approve"))

    def test_an_event_for_another_stage_is_ignored(self):
        analysis_id, submitted = self.submit()
        stray = envelope(ReviewRecorded(aggregate_id=analysis_id, correlation_id=analysis_id, action="approve"))
        self.finish(Delivery(stray))
        self.assertEqual(self.analysis(analysis_id).status, "running")
        with self.assertRaisesRegex(Rejected, "analysis_not_found"):
            self.finish(Delivery(envelope(ReviewRecorded(aggregate_id="missing", correlation_id="missing", action="approve"))))


def event(name, event_type="claim.submitted"):
    return Envelope(name, event_type, 1, "a1", "a1", datetime(2026, 6, 1, tzinfo=timezone.utc))


class RelayTests(unittest.TestCase):
    def relay(self, outbox, publisher, batch=10):
        return RelayEvents(outbox, publisher, lambda: batch)

    def test_waiting_events_are_published_in_order_and_marked(self):
        outbox, publisher = MemoryOutbox(event("e1"), event("e2"), event("e3")), FakePublisher()
        relay = self.relay(outbox, publisher)
        self.assertEqual(relay(), 3)
        self.assertEqual([item.event_id for item in publisher.published], ["e1", "e2", "e3"])
        self.assertEqual((outbox.rows, relay()), ([], 0))

    def test_a_failed_event_is_postponed_and_the_rest_wait(self):
        outbox, publisher = MemoryOutbox(event("e1"), event("e2", "review.recorded"), event("e3")), FakePublisher("review.recorded")
        relay = self.relay(outbox, publisher)
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.assertEqual(relay(), 1)
        self.assertIn("NackError", str(logs.output))
        self.assertEqual([(row[0].event_id, row[1], row[2]) for row in outbox.rows], [("e2", 1, 1), ("e3", 0, 0.0)])
        # The postponed event no longer holds the others back.
        self.assertEqual(relay(), 1)
        self.assertEqual([item.event_id for item in publisher.published], ["e1", "e3"])

    def test_the_wait_grows_with_every_failure(self):
        outbox, publisher = MemoryOutbox(event("e1")), FakePublisher("claim.submitted")
        relay, waits = self.relay(outbox, publisher), []
        for _ in range(8):
            with self.assertLogs("App.modules.agents", "WARNING"):
                relay()
            waits.append(outbox.rows[0][2])
            outbox.rows[0][2] = 0.0
        self.assertEqual(waits, [1, 2, 4, 8, 16, 32, 60, 60])

    def test_a_stop_before_marking_publishes_the_event_again(self):
        outbox, publisher = MemoryOutbox(event("e1")), FakePublisher()
        with patch.object(outbox, "published", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.relay(outbox, publisher)()
        self.assertEqual(self.relay(outbox, publisher)(), 1)
        self.assertEqual([item.event_id for item in publisher.published], ["e1", "e1"])


if __name__ == "__main__":
    unittest.main()
