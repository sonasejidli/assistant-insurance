"""The rules that check and combine what the agents report."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import unittest

from App.modules.agents.domain.claim import ClaimFacts
from App.modules.agents.domain.coverage import Coverage, Exclusion, PolicyTerms, assess_coverage, outside
from App.modules.agents.domain.decision import InvalidReview, Recommendation, Review, finalize, recommend
from App.modules.agents.domain.grounding import amounts, quoted, quotes_amount, quotes_date
from App.modules.agents.domain.legal import LegalEvidence, Passage, SourceReference, applies, cite, legal_warnings
from App.modules.agents.domain.redaction import redact
from App.modules.agents.domain.risk import RelatedClaim, Risk, RiskAssessment, rule_risks
from App.modules.agents.domain.state import Step, next_agent


FACTS = ClaimFacts("A car was damaged.", "collision", date(2026, 5, 12), date(2026, 5, 13), Decimal("1200.50"), "AZN", ("police.txt",))
# The period is a field of the insurer's record. The limit of 5 000 is what the model read in the text: it used to be
# a term like the period, and now stands apart as unverified, because nothing confirms it.
TERMS = PolicyTerms(date(2026, 1, 1), date(2026, 12, 31), None, None, "AZN")
COVERED = Coverage("covered", ("clause_grants_coverage",), "submitted", TERMS, "The insurer covers collisions.",
                   unverified=PolicyTerms(limit=Decimal(5000), currency="AZN"))
LEGAL, RISKS = LegalEvidence(), RiskAssessment()


class GroundingTests(unittest.TestCase):
    def test_quotes_are_found_despite_case_and_line_breaks(self):
        self.assertTrue(quoted("THE  insurer\npays", ["Then the insurer pays."]))
        for quote in (None, "", "a", "the insurer refuses"):
            self.assertFalse(quoted(quote, ["Then the insurer pays a sum."]), quote)

    def test_amounts_are_read_in_both_notations(self):
        for text, value in (("1 200,50 AZN", "1200.50"), ("1,200.50", "1200.50"), ("1.200,50", "1200.50"), ("1.250", "1250"),
                            ("1200", "1200"), ("12,5", "12.5"), ("10 000 000", "10000000")):
            self.assertIn(Decimal(value), amounts(text), text)
        self.assertEqual(amounts("in 2026 5000 AZN"), {Decimal(2026), Decimal(5000)})

    def test_an_amount_has_to_stand_in_its_own_quote(self):
        self.assertTrue(quotes_amount("costs 1 200 AZN", Decimal(1200), ["It costs 1 200 AZN."]))
        self.assertFalse(quotes_amount("costs 1 200 AZN", Decimal(12000), ["It costs 1 200 AZN."]))
        self.assertFalse(quotes_amount("costs 900 AZN", Decimal(900), ["It costs 1 200 AZN."]))

    def test_a_date_counts_only_if_its_quote_holds_the_day(self):
        day = date(2026, 5, 12)
        for quote in ("On 12.05.2026", "2026-05-12", "12/05/2026", "12-05-2026", "On May 12, 2026", "12 May 2026", "12th of May 2026",
                      "2026-cı il mayın 12-də", "12 may 2026-cı il tarixində", "12 мая 2026 года", "12 MAY 2026"):
            self.assertTrue(quotes_date(quote, day, [f"Text. {quote} it happened."]), quote)
        self.assertTrue(quotes_date("12 İyun 2026", date(2026, 6, 12), ["Hadisə 12 İyun 2026 tarixində baş verib."]))
        for quote, why in (("On 21.05.2026", "another day"), ("On 12.06.2026", "another month"), ("On 12.05.2027", "another year"),
                           ("On 12.05.26", "a year of two digits"), ("05/12/2026", "the month first"), ("12 June 2026", "another month by name"),
                           ("12 iyun 2026", "another month by name"), ("on the twelfth of May 2026", "the day in words"),
                           ("12 May", "no year"), ("May 2026", "no day"), ("the 12 dismayed drivers of 2026", "no month at the start of a word"),
                           ("12 V 2026", "a month written another way"), ("my car was hit", "no date at all")):
            self.assertFalse(quotes_date(quote, day, [f"Text. {quote} it happened."]), why)
        self.assertFalse(quotes_date("On 12.05.2026", day, ["Another text."]), "the quote has to stand in the text")


class RedactionTests(unittest.TestCase):
    def test_identifiers_are_removed(self):
        for secret in ("a.b+c@example.com", "+994 50 123 45 67", "(050) 123-45-67", "0501234567", "4242 4242 4242 4242",
                       "AZ21NABZ00000000137010001944", "AZE12345678", "AA1234567", "5ABC12D"):
            text = redact(f"Contact: {secret}, thanks.")
            self.assertRegex(text, r"^Contact: \[(EMAIL|PHONE|CARD|IBAN|ID)\], thanks\.$", secret)

    def test_facts_survive(self):
        text = "On 12.05.2026 damage of 1 200 000,50 AZN, law 165-IVQ, article 58.1, year 2026, insured sum 10000000"
        self.assertEqual(redact(text), text)
        self.assertEqual(redact(redact("5ABC12D")), "[ID]")


class CoverageTests(unittest.TestCase):
    def assess(self, facts=FACTS, terms=TERMS, opinion="covered", clause="clause", exclusions=()):
        result = assess_coverage(facts, terms, opinion=opinion, clause=clause, exclusions=exclusions, contract="submitted")
        return result.status, result.reasons

    def test_coverage_needs_a_clause_and_a_known_period(self):
        self.assertEqual(self.assess(), ("covered", ("clause_grants_coverage",)))
        self.assertEqual(self.assess(clause=None), ("undetermined", ("no_supporting_clause",)))
        self.assertEqual(self.assess(terms=replace(TERMS, end=None)), ("undetermined", ("policy_period_unknown",)))
        self.assertEqual(self.assess(facts=replace(FACTS, event_date=None)), ("undetermined", ("event_date_unknown",)))

    def test_dates_outweigh_the_opinion_of_the_model(self):
        for day, status in ((date(2025, 12, 31), "not_covered"), (date(2026, 1, 1), "covered"), (date(2026, 12, 31), "covered"),
                            (date(2027, 1, 1), "not_covered")):
            self.assertEqual(self.assess(facts=replace(FACTS, event_date=day))[0], status, day)

    def test_both_days_of_a_period_belong_to_it_and_a_missing_day_puts_nothing_outside(self):
        start, end = date(2026, 1, 1), date(2026, 12, 31)
        for day, expected in ((date(2025, 12, 31), True), (start, False), (end, False), (date(2027, 1, 1), True), (None, False)):
            self.assertIs(outside(day, start, end), expected, day)
        self.assertIs(outside(date(2027, 1, 1), start, None), False)
        self.assertIs(outside(date(2025, 1, 1), None, end), False)
        self.assertIs(outside(date(2025, 1, 1), None, None), False)
        # One known day is enough to put an event outside.
        self.assertIs(outside(date(2025, 12, 31), start, None), True)
        self.assertIs(outside(date(2027, 1, 1), None, end), True)

    def test_exclusions_and_refusals(self):
        self.assertEqual(self.assess(exclusions=(Exclusion("racing", ""),)), ("not_covered", ("exclusion_applies",)))
        self.assertEqual(self.assess(opinion="not_covered"), ("not_covered", ("clause_denies_coverage",)))
        self.assertEqual(self.assess(opinion="not_covered", clause=None), ("undetermined", ("no_supporting_clause",)))
        self.assertEqual(self.assess(opinion="undetermined"), ("undetermined", ("contract_unclear",)))


class CitationTests(unittest.TestCase):
    def test_only_passages_that_contain_the_quote_are_cited(self):
        passages = {"P1": Passage(SourceReference("a.pdf"), "The insurer pays in 5 days."), "P2": Passage(SourceReference("b.pdf"), "Other.")}
        finding = cite("It pays.", "pays in 5 days", ["P1", "P2", "P9", "P1"], passages)
        self.assertEqual([source.document for source in finding.sources], ["a.pdf"])
        self.assertIsNone(cite("It pays.", "pays in 9 days", ["P1"], passages))
        self.assertIsNone(cite("It pays.", "pays in 5 days", ["Article 99"], passages))

    def test_the_names_of_passages_become_references(self):
        passages = {"P1": Passage(SourceReference("a.pdf", law_name="Law A", article="5", clause="5.1"), "The insurer pays."),
                    "P12": Passage(SourceReference("b.pdf"), "Other.")}
        finding = cite("P1-də ödəniş var (P12), P10 and AP1 stay.", "The insurer pays", ["P1"], passages)
        self.assertEqual(finding.statement, "“Law A” 5.1-də ödəniş var (“b.pdf”), P10 and AP1 stay.")

    def test_only_laws_for_the_type_of_insurance_apply(self):
        def source(kind, insurance_type=None):
            return SourceReference("a.pdf", kind=kind, insurance_type=insurance_type)

        for item, contract, expected in (
            (source("law"), "voluntary", True), (source("law"), None, True),
            (source("law", "compulsory"), "compulsory", True), (source("law", "compulsory"), "voluntary", False),
            (source("law", "occupational"), "voluntary", False), (source("law", "occupational"), "compulsory", False),
            (source("law", "compulsory"), None, False), (source("cabinet_decision"), "voluntary", False),
            (source("cabinet_decision", "medical"), "medical", True), (source(None), "voluntary", False),
            (source(None, "compulsory"), "compulsory", False),
        ):
            with self.subTest(source=item, contract=contract):
                self.assertIs(applies(item, contract), expected)

    def test_an_unknown_type_of_insurance_is_pointed_out(self):
        self.assertEqual(legal_warnings((), "voluntary"), ("no_legal_sources",))
        self.assertEqual(legal_warnings((), None), ("insurance_type_unknown", "no_legal_sources"))


class RiskTests(unittest.TestCase):
    def kinds(self, facts=FACTS, coverage=COVERED, related=(), days=30, **more):
        return {risk.kind: risk.severity for risk in rule_risks(facts, coverage, LEGAL, related, early_claim_days=days, **more)}

    def test_an_ordinary_claim_only_mentions_the_unverified_contract(self):
        self.assertEqual(self.kinds(), {"contract_not_verified": "low"})
        self.assertEqual(self.kinds(coverage=replace(COVERED, contract="insurer_system")), {})

    def test_contradictions_between_the_findings(self):
        cases = {
            "reported_before_event": {"facts": replace(FACTS, notification_date=date(2026, 5, 11))},
            "event_soon_after_policy_start": {"facts": replace(FACTS, event_date=date(2026, 1, 31))},
            # Was claim_exceeds_limit: the limit is one that only the text states.
            "claim_exceeds_unverified_limit": {"facts": replace(FACTS, claimed_amount=Decimal(5001))},
            "facts_not_in_text": {"facts": replace(FACTS, unsupported=("event_type",))},
            "documents_not_attached": {"facts": replace(FACTS, missing_documents=("invoice",))},
            "other_claim_for_same_date": {"related": (RelatedClaim("C-2", FACTS.event_date),)},
            "event_outside_policy_period": {"coverage": replace(COVERED, reasons=("event_outside_policy_period",))},
            "event_outside_recorded_period": {"coverage": replace(COVERED, status="undetermined", reasons=("event_outside_recorded_period",))},
            "claim_exceeds_property_limit": {"coverage": replace(COVERED, terms=replace(TERMS, property_limit=Decimal(1200)))},
            "contract_terms_not_in_text": {"coverage": replace(COVERED, unsupported=("limit",))},
        }
        for kind, changes in cases.items():
            with self.subTest(kind=kind):
                self.assertEqual(set(self.kinds(**changes)) - {"contract_not_verified"}, {kind})
        self.assertNotIn("other_claim_for_same_date", self.kinds(related=(RelatedClaim("C-2", date(2026, 1, 2)),)))

    def test_the_period_of_the_record_is_shown_with_its_days_and_is_a_high_risk(self):
        coverage = replace(COVERED, status="undetermined", reasons=("event_outside_recorded_period", "contract_differs_from_record"),
                           terms=replace(TERMS, start=date(2026, 6, 1)))
        def period_risks(facts, *reasons):
            return [(risk.kind, risk.severity, risk.origin, risk.evidence)
                    for risk in rule_risks(facts, replace(coverage, reasons=reasons), LEGAL, early_claim_days=30) if "period" in risk.kind]

        shown = ("high", "rule", ("2026-05-12", "2026-06-01", "2026-12-31"))
        self.assertEqual(period_risks(FACTS, *coverage.reasons), [("event_outside_recorded_period", *shown)])
        # A claim that is denied for another reason carries the day of the record as well, and the expert is shown it.
        self.assertEqual(period_risks(FACTS, "exclusion_applies", "event_outside_recorded_period"), [("event_outside_recorded_period", *shown)])
        # No reading of a coverage gives both reasons. If one ever does, the same one is named in every process.
        self.assertEqual(period_risks(FACTS, "event_outside_recorded_period", "event_outside_policy_period"), [("event_outside_policy_period", *shown)])
        self.assertEqual(period_risks(None, "event_outside_recorded_period"), [])

    def test_the_limit_for_property_is_compared_in_its_own_currency_only(self):
        limited = replace(COVERED, terms=replace(TERMS, property_limit=Decimal(1200)))
        self.assertIn("claim_exceeds_property_limit", self.kinds(coverage=limited))
        self.assertEqual([(risk.severity, risk.origin, risk.evidence) for risk in rule_risks(FACTS, limited, LEGAL, early_claim_days=30)
                          if risk.kind == "claim_exceeds_property_limit"], [("medium", "rule", ("1200.50", "1200"))])
        self.assertNotIn("claim_exceeds_property_limit", self.kinds(replace(FACTS, claimed_amount=Decimal(1200)), limited))
        self.assertNotIn("claim_exceeds_property_limit", self.kinds(replace(FACTS, currency="USD"), limited))
        self.assertNotIn("claim_exceeds_unverified_limit", self.kinds(coverage=limited))

    def test_a_contract_handed_in_for_a_number_the_insurer_does_not_know(self):
        unknown = Coverage("undetermined", ("policy_not_found",), "none")
        self.assertEqual(self.kinds(coverage=unknown, contract_submitted=True), {"contract_for_unknown_policy": "high"})
        self.assertEqual(self.kinds(coverage=unknown), {})
        self.assertNotIn("contract_for_unknown_policy", self.kinds(contract_submitted=True))
        self.assertNotIn("contract_for_unknown_policy", self.kinds(coverage=Coverage("undetermined", ("no_contract",), "none"), contract_submitted=True))

    def test_the_early_claim_threshold_is_a_setting(self):
        facts = replace(FACTS, event_date=date(2026, 1, 31))  # 30 days after the start
        for days, flagged in ((30, True), (29, False), (0, False), (90, True)):
            self.assertEqual("event_soon_after_policy_start" in self.kinds(facts, days=days), flagged, days)

    def test_nothing_is_compared_when_the_findings_are_missing(self):
        self.assertEqual(rule_risks(None, None, None, early_claim_days=30), ())


class RecommendationTests(unittest.TestCase):
    def recommend(self, facts=FACTS, coverage=COVERED, risks=RISKS, failed=()):
        return recommend(facts, coverage, LEGAL, risks, failed)

    def test_outcomes(self):
        high = RiskAssessment((Risk("reported_before_event", "high", "rule"),))
        cases = (
            ({}, "approve", Decimal("1200.50")),
            # Was an approval cut to 5 000. Only the text states that limit, so the expert sets the amount.
            ({"facts": replace(FACTS, claimed_amount=Decimal(9000))}, None, None),
            ({"facts": replace(FACTS, claimed_amount=Decimal(5000))}, "approve", Decimal(5000)),
            ({"coverage": replace(COVERED, unverified=PolicyTerms(limit=Decimal(5000), currency="USD"))}, None, None),
            # The model named a day that its quote does not state: the expert reads the claim, nobody asks the claimant again.
            ({"facts": replace(FACTS, event_date=None, missing_information=("event_date",), unsupported=("event_date",))}, None, None),
            ({"coverage": replace(COVERED, status="not_covered")}, "deny", None),
            ({"facts": replace(FACTS, missing_information=("event_date",))}, "request_information", None),
            ({"facts": replace(FACTS, missing_documents=("invoice",))}, "request_information", None),
            ({"coverage": Coverage("undetermined", ("no_contract",), "none")}, "request_information", None),
            ({"coverage": Coverage("undetermined", ("policy_not_found",), "none")}, "request_information", None),
            ({"coverage": replace(COVERED, status="undetermined", reasons=("contract_differs_from_record",))}, None, None),
            ({"coverage": replace(COVERED, status="undetermined", reasons=("event_outside_recorded_period",))}, None, None),
            ({"coverage": replace(COVERED, status="not_covered", reasons=("exclusion_applies", "contract_differs_from_record"))}, "deny", None),
            ({"coverage": replace(COVERED, status="undetermined")}, None, None),
            ({"risks": high}, None, None),
            ({"risks": RiskAssessment((Risk("inconsistent_amounts", "medium", "model"),))}, None, None),
            ({"risks": RiskAssessment((Risk("inconsistent_amounts", "low", "model"), Risk("claim_exceeds_unverified_limit", "medium", "rule")))},
             "approve", Decimal("1200.50")),
            ({"facts": replace(FACTS, currency="USD")}, None, None),
            ({"failed": ("legal",)}, None, None),
            ({"risks": None}, None, None),
        )
        for changes, outcome, amount in cases:
            with self.subTest(changes=changes):
                result = self.recommend(**changes)
                self.assertEqual((result.outcome, result.amount), (outcome, amount))
                self.assertTrue(result.reasons)

    def test_a_lower_limit_that_only_the_text_states_leaves_the_amount_to_the_expert(self):
        def read(limit, currency="AZN"):
            result = self.recommend(coverage=replace(COVERED, unverified=PolicyTerms(limit=limit and Decimal(limit), currency=currency)))
            return result.outcome, result.amount, result.reasons

        approved = ("approve", Decimal("1200.50"), ("clause_grants_coverage",))
        self.assertEqual((read(None), read("1200.50"), read(40000)), (approved,) * 3)
        left = (None, None, ("clause_grants_coverage", "claim_exceeds_unverified_limit"))
        self.assertEqual((read(1200), read(40000, "USD"), read(40000, None)), (left,) * 3)  # also a limit that cannot be compared

    def test_the_limit_for_property_never_cuts_an_amount_by_itself(self):
        """Nobody has established which part of a claim is damage to property, so above that limit the expert decides."""
        def limited(amount, **terms):
            return self.recommend(coverage=replace(COVERED, terms=replace(TERMS, property_limit=Decimal(amount), **terms)))

        above = limited(1200)
        self.assertEqual((above.outcome, above.amount, above.currency), (None, None, None))
        self.assertEqual(above.reasons, ("clause_grants_coverage", "claim_exceeds_property_limit"))
        for amount in ("1200.50", "9000"):
            within = limited(amount)
            self.assertEqual((within.outcome, within.amount, within.reasons), ("approve", Decimal("1200.50"), ("clause_grants_coverage",)))
        # Was: the limit of the contract still cuts. That limit is one that only the text states, so nothing is cut
        # to it any more and a claim above it is left to the expert, whatever the limit for property is.
        both = self.recommend(replace(FACTS, claimed_amount=Decimal(9000)), replace(COVERED, terms=replace(TERMS, property_limit=Decimal(9000))))
        self.assertEqual((both.outcome, both.amount, both.reasons), (None, None, ("clause_grants_coverage", "claim_exceeds_unverified_limit")))
        over_both = self.recommend(replace(FACTS, claimed_amount=Decimal(9000)), replace(COVERED, terms=replace(TERMS, property_limit=Decimal(8000))))
        self.assertEqual((over_both.outcome, over_both.amount), (None, None))
        self.assertEqual(over_both.reasons, ("clause_grants_coverage", "claim_exceeds_property_limit"))
        self.assertEqual(limited(1200, limit=None).outcome, None)
        other_currency = self.recommend(replace(FACTS, currency="USD"), replace(COVERED, terms=replace(TERMS, property_limit=Decimal(1))))
        self.assertEqual(other_currency.reasons, ("currency_unclear",))

    def test_a_deductible_is_pointed_out_and_not_subtracted(self):
        result = self.recommend(coverage=replace(COVERED, terms=replace(TERMS, deductible=Decimal(100))))
        self.assertEqual(result.amount, Decimal("1200.50"))
        self.assertIn("deductible_not_subtracted", result.reasons)


class ReviewTests(unittest.TestCase):
    recommendation = Recommendation("approve", (), Decimal(100), "AZN")

    def review(self, action, comment="", **changes):
        return Review(action, "expert@example.com", datetime(2026, 6, 1, tzinfo=timezone.utc), comment, **changes)

    def test_only_the_review_produces_a_decision(self):
        approved = finalize(self.recommendation, self.review("approve"))
        self.assertEqual((approved.outcome, approved.amount, approved.currency), ("approve", Decimal(100), "AZN"))
        edited = finalize(self.recommendation, self.review("edit", "Less damage", outcome="approve", amount=Decimal(50), currency="AZN"))
        self.assertEqual(edited.amount, Decimal(50))
        denied = finalize(self.recommendation, self.review("edit", "Not covered", outcome="deny"))
        self.assertEqual((denied.outcome, denied.amount), ("deny", None))
        self.assertIsNone(finalize(self.recommendation, self.review("reject", "Wrong contract")))

    def test_incomplete_reviews_are_refused(self):
        cases = (
            (self.recommendation, self.review("reject"), "comment_required"),
            (self.recommendation, self.review("edit", " ", outcome="deny"), "comment_required"),
            (self.recommendation, self.review("edit", "Because"), "outcome_required"),
            (self.recommendation, self.review("edit", "Because", outcome="approve"), "amount_required"),
            (Recommendation(None, ()), self.review("approve"), "outcome_required"),
        )
        for recommendation, review, problem in cases:
            with self.subTest(review=review), self.assertRaisesRegex(InvalidReview, problem):
                finalize(recommendation, review)


class SupervisorTests(unittest.TestCase):
    def order(self, **statuses):
        steps, names = (), []
        while name := next_agent(steps):
            names.append(name)
            steps = (*steps, Step(name, statuses.get(name, "completed"), 1.0))
        return names

    def test_order(self):
        self.assertEqual(self.order(), ["claims", "policy", "legal", "risk"])
        self.assertEqual(self.order(policy="failed", legal="failed"), ["claims", "policy", "legal", "risk"])
        self.assertEqual(self.order(claims="failed"), ["claims", "risk"])


if __name__ == "__main__":
    unittest.main()
