"""What a submitter and an expert are shown of the same analysis."""

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import unittest

from App.modules.agents.application.access import Actor, visible
from App.modules.agents.domain.coverage import Coverage, PolicyTerms
from App.modules.agents.domain.decision import Recommendation
from App.modules.agents.domain.risk import Risk, RiskAssessment
from App.modules.agents.domain.state import Analysis, AnalysisState
from tests.agents.support import CLAIM


NOW = datetime(2026, 5, 14, tzinfo=timezone.utc)
OWNER, EXPERT, STRANGER = Actor("owner@example.com", False), Actor("expert@example.com", True), Actor("stranger@example.com", False)


def analysis(*reasons, submitted_by=OWNER.email):
    state = AnalysisState(CLAIM, coverage=Coverage("undetermined", reasons, "none"),
                          risks=RiskAssessment((Risk("contract_for_unknown_policy", "high", "rule"),)),
                          recommendation=Recommendation("request_information", reasons))
    return Analysis("a" * 32, submitted_by, "awaiting_review", state, NOW, NOW)


class VisibleTests(unittest.TestCase):
    def test_the_submitter_is_not_told_that_the_insurer_does_not_know_the_number(self):
        shown = visible(analysis("policy_not_found"), OWNER)
        self.assertEqual((shown.state.coverage.status, shown.state.coverage.reasons, shown.state.coverage.contract),
                         ("undetermined", ("contract_not_confirmed",), "none"))
        self.assertEqual((shown.state.risks, shown.state.recommendation), (None, None))
        self.assertNotIn("policy_not_found", repr(shown))
        self.assertNotIn("contract_for_unknown_policy", repr(shown))

    def test_the_expert_reads_the_exact_reason(self):
        whole = analysis("policy_not_found")
        self.assertIs(visible(whole, EXPERT), whole)
        self.assertEqual((whole.state.coverage.reasons, whole.state.recommendation.reasons), (("policy_not_found",),) * 2)

    def test_an_expert_who_submitted_the_claim_reads_what_a_submitter_reads(self):
        own = visible(analysis("policy_not_found", submitted_by=EXPERT.email), EXPERT)
        self.assertEqual(own.state.coverage.reasons, ("contract_not_confirmed",))

    def test_other_reasons_stay_as_they_are_and_nothing_is_named_twice(self):
        for reasons in (("no_contract",), ("event_date_unknown", "policy_period_unknown"), ("contract_differs_from_record",), ()):
            self.assertEqual(visible(analysis(*reasons), OWNER).state.coverage.reasons, reasons)
        self.assertEqual(visible(analysis("policy_not_found", "contract_not_confirmed", "no_contract"), OWNER).state.coverage.reasons,
                         ("contract_not_confirmed", "no_contract"))
        self.assertEqual(visible(analysis("no_contract", "policy_not_found"), OWNER).state.coverage.reasons,
                         ("no_contract", "contract_not_confirmed"))

    def test_what_the_model_read_in_the_text_is_shown_to_the_expert_only(self):
        """Nothing confirms it, so a submitter is not shown it beside the terms of the insurer's record."""
        whole = analysis("policy_period_unknown")
        read, known = PolicyTerms(limit=Decimal(5000), currency="AZN"), PolicyTerms(currency="AZN")
        whole = replace(whole, state=replace(whole.state, coverage=replace(whole.state.coverage, terms=known, unverified=read)))
        self.assertEqual(visible(whole, EXPERT).state.coverage.unverified, read)
        shown = visible(whole, OWNER).state.coverage
        self.assertEqual((shown.unverified, shown.terms), (PolicyTerms(), known))

    def test_an_analysis_without_a_coverage_finding_and_one_of_somebody_else(self):
        bare = replace(analysis(), state=AnalysisState(CLAIM))
        self.assertIsNone(visible(bare, OWNER).state.coverage)
        self.assertIsNone(visible(analysis("policy_not_found"), STRANGER))


if __name__ == "__main__":
    unittest.main()
