"""The events of a claim and the rules for trying failed work again."""

from dataclasses import FrozenInstanceError, fields
from datetime import datetime, timezone
import unittest

from App.modules.agents.domain.events import (EVENTS, AnalysisFailed, ClaimSubmitted, DecisionFinalized, Delivery, Envelope,
                                               Event, HumanReviewRequired, ReviewRecorded, envelope, known)
from App.modules.agents.domain.retry import RetryPolicy, backoff


class EventTests(unittest.TestCase):
    def test_every_event_carries_what_connects_and_orders_it(self):
        first = ClaimSubmitted(aggregate_id="a1", correlation_id="c1")
        second = ClaimSubmitted(aggregate_id="a1", correlation_id="c1")
        self.assertEqual((first.aggregate_id, first.correlation_id, first.version), ("a1", "c1", 1))
        self.assertRegex(first.event_id, r"^[0-9a-f]{32}$")
        self.assertNotEqual(first.event_id, second.event_id)
        self.assertEqual(first.occurred_at.tzinfo, timezone.utc)

    def test_events_cannot_be_changed(self):
        event = ReviewRecorded(aggregate_id="a1", correlation_id="c1", action="approve")
        for name in ("action", "event_id", "aggregate_id"):
            with self.subTest(name=name), self.assertRaises(FrozenInstanceError):
                setattr(event, name, "x")

    def test_the_names_are_the_contract(self):
        self.assertEqual(EVENTS, {"claim.submitted": ClaimSubmitted, "review.required": HumanReviewRequired,
                                  "review.recorded": ReviewRecorded, "decision.finalized": DecisionFinalized,
                                  "analysis.failed": AnalysisFailed})
        self.assertTrue(all(issubclass(kind, Event) and kind.version == 1 for kind in EVENTS.values()))

    def test_no_event_has_room_for_text_of_a_claim(self):
        allowed = {"aggregate_id", "correlation_id", "event_id", "occurred_at", "action", "status", "stage", "reason"}
        for kind in EVENTS.values():
            with self.subTest(kind=kind.__name__):
                self.assertLessEqual({item.name for item in fields(kind)}, allowed)

    def test_an_envelope_has_the_same_fields_for_every_event(self):
        at = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
        failed = AnalysisFailed(aggregate_id="a1", correlation_id="c1", event_id="e1", occurred_at=at, stage="analysis",
                                reason="TimeoutError")
        self.assertEqual(envelope(failed), Envelope("e1", "analysis.failed", 1, "a1", "c1", at,
                                                    {"stage": "analysis", "reason": "TimeoutError"}))
        self.assertEqual(envelope(ClaimSubmitted(aggregate_id="a1", correlation_id="c1")).payload, {})

    def test_unknown_events_and_versions_are_not_understood(self):
        at = datetime(2026, 6, 1, tzinfo=timezone.utc)
        self.assertTrue(known(Envelope("e1", "claim.submitted", 1, "a1", "c1", at)))
        self.assertFalse(known(Envelope("e1", "claim.submitted", 2, "a1", "c1", at)))
        self.assertFalse(known(Envelope("e1", "claim.deleted", 1, "a1", "c1", at)))

    def test_a_delivery_is_the_first_attempt_unless_told_otherwise(self):
        delivery = Delivery(envelope(ClaimSubmitted(aggregate_id="a1", correlation_id="c1")))
        self.assertEqual((delivery.attempt, delivery.last, delivery.replayed), (1, False, False))


class RetryTests(unittest.TestCase):
    def test_three_waits_allow_four_attempts(self):
        policy = RetryPolicy()
        self.assertEqual(policy.max_attempts, 4)
        self.assertEqual([policy.last(attempt) for attempt in (1, 3, 4, 5)], [False, False, True, True])

    def test_the_waits_grow_and_vary_within_the_jitter(self):
        policy = RetryPolicy((10, 60, 300), 0.2)
        self.assertEqual([policy.delay(attempt, 0.5) for attempt in (1, 2, 3)], [10, 60, 300])
        self.assertEqual((policy.delay(1, 0), policy.delay(1, 1)), (8, 12))
        self.assertEqual((policy.delay(3, 0), policy.delay(3, 1)), (240, 360))
        self.assertEqual(RetryPolicy((10,), 0).delay(1, 0.9), 10)

    def test_attempts_outside_the_list_use_the_nearest_wait(self):
        policy = RetryPolicy((10, 60), 0)
        self.assertEqual((policy.delay(0, 0.5), policy.delay(9, 0.5)), (10, 60))

    def test_a_wait_is_never_shorter_than_asked(self):
        policy = RetryPolicy((10, 60, 300), 0.2)
        self.assertEqual(policy.delay(1, 0.5, at_least=30), 30)
        self.assertEqual(policy.delay(3, 0.5, at_least=30), 300)

    def test_backoff_doubles_up_to_its_limit(self):
        self.assertEqual([backoff(failures) for failures in (0, 1, 2, 3, 4, 7, 50)], [1, 1, 2, 4, 8, 60, 60])
        self.assertEqual(backoff(3, first=5, limit=15), 15)


if __name__ == "__main__":
    unittest.main()
