"""The claim analysis routes with storage in memory."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from App.modules.agents.application.ports import Rejected
from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision
from App.modules.agents.application.use_cases.finish_decision import FinishDecision
from App.modules.agents.application.use_cases.get_analysis import GetAnalysis
from App.modules.agents.application.use_cases.run_analysis import RunAnalysis
from App.modules.agents.domain.events import Delivery
from App.modules.agents.presentation.routes import AnalysisRoutes
from tests.agents.support import CLAIM, FakeModel, FakeTools, MemoryAnalyses, deliver, make_team, make_workflow, replies


# The number is the one the stand-in for the insurer's system knows: only the period of its record leads to an approval.
BODY = {"description": CLAIM.description, "policy_text": CLAIM.policy_text, "policy_number": CLAIM.policy_number, "language": "en",
        "documents": [{"name": item.name, "text": item.text} for item in CLAIM.documents]}
ACCOUNTS = {"owner": False, "stranger": False, "expert": True, "second": True}
MISSING = "0" * 32


class RouteCase(unittest.TestCase):
    def setUp(self):
        self.start_application()

    def start_application(self, model=None, tools=None):
        self.repository = MemoryAnalyses()
        self.workflow = make_workflow(make_team(model or FakeModel(), tools=tools))
        self.handlers = {"claim.submitted": RunAnalysis(self.repository, self.workflow),
                         "review.recorded": FinishDecision(self.repository, self.workflow)}
        routes = AnalysisRoutes(AnalyzeClaim(self.repository), GetAnalysis(self.repository), ApproveDecision(self.repository),
                                self.account)
        app = FastAPI()
        app.include_router(routes.router())
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def work(self, **delivery):
        """Stand in for the relay, the broker and the worker."""
        deliver(self.repository, self.handlers, **delivery)

    @staticmethod
    def account(request):
        name = request.headers.get("X-User")
        if name not in ACCOUNTS:
            raise HTTPException(401, "session_required")
        return SimpleNamespace(email=f"{name}@example.com", reviewer=ACCOUNTS[name])

    def submit(self, user="owner", work=True, **changes):
        response = self.client.post("/claims/analyses", json={**BODY, **changes}, headers={"X-User": user})
        self.assertEqual(response.status_code, 202, response.text)
        if work:
            self.work()
        return response.json()["id"]

    def get(self, analysis_id, user="expert"):
        return self.client.get(f"/claims/analyses/{analysis_id}", headers={"X-User": user})

    def decide(self, analysis_id, user="expert", work=True, **body):
        response = self.client.post(f"/claims/analyses/{analysis_id}/decision", json=body, headers={"X-User": user})
        if work:
            self.work()
        return response


class AnalysisRouteTests(RouteCase):
    def test_nothing_takes_effect_before_the_expert_approves(self):
        analysis = self.submit()
        waiting = self.get(analysis).json()
        self.assertEqual((waiting["status"], waiting["decision"], waiting["review"]), ("awaiting_review", None, None))
        self.assertEqual((waiting["recommendation"]["outcome"], waiting["recommendation"]["amount"]), ("approve", "1200.50"))
        response = self.decide(analysis, work=False, action="approve", comment="Checked")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        # The decision is saved, and a worker makes it final afterwards.
        saved = response.json()
        self.assertEqual((saved["status"], saved["decision"], saved["job"]), ("finalizing", None, {"status": "pending", "attempts": 0}))
        self.assertEqual((saved["review"]["reviewer"], saved["review"]["comment"]), ("expert@example.com", "Checked"))
        self.assertTrue(saved["review"]["decided_at"])
        self.work()
        done = self.get(analysis).json()
        self.assertEqual((done["status"], done["decision"]["outcome"], done["decision"]["amount"]), ("completed", "approve", "1200.50"))
        self.assertEqual(done["job"], {"status": "succeeded", "attempts": 1})

    def test_the_answer_does_not_wait_for_the_agents(self):
        response = self.client.post("/claims/analyses", json=BODY, headers={"X-User": "owner"})
        self.assertEqual(response.status_code, 202)
        started = response.json()
        self.assertEqual((started["status"], started["job"]), ("running", {"status": "pending", "attempts": 0}))
        analysis = started["id"]
        self.assertEqual(self.decide(analysis, action="approve").status_code, 409)
        self.work()
        shown = self.get(analysis).json()
        self.assertEqual((shown["status"], shown["job"]), ("awaiting_review", {"status": "succeeded", "attempts": 1}))

    def test_the_job_shows_the_attempts(self):
        analysis = self.submit(work=False)
        with patch.object(self.workflow, "run", side_effect=ConnectionError), self.assertRaises(ConnectionError):
            self.work()
        self.assertEqual(self.get(analysis, "owner").json()["job"], {"status": "pending", "attempts": 1})
        listed = self.client.get("/claims/analyses", headers={"X-User": "owner"}).json()["analyses"]
        self.assertEqual(listed[0]["job"], {"status": "pending", "attempts": 1})

    def test_reject_and_edit(self):
        analysis = self.submit()
        self.assertEqual(self.decide(analysis, action="reject").json()["detail"], "comment_required")
        self.decide(analysis, action="reject", comment="Wrong contract")
        rejected = self.get(analysis).json()
        self.assertEqual((rejected["status"], rejected["decision"]), ("rejected", None))
        other = self.submit()
        self.decide(other, action="edit", comment="Part", outcome="approve", amount="300.00", currency="AZN")
        edited = self.get(other).json()
        self.assertEqual((edited["status"], edited["decision"]["amount"]), ("completed", "300.00"))

    def test_a_case_is_decided_once(self):
        analysis = self.submit()
        self.assertEqual(self.decide(analysis, work=False, action="approve").status_code, 202)
        # A second expert is refused from the moment the first decision is saved, not only once it is final.
        self.assertEqual(self.decide(analysis, "second", work=False, action="reject", comment="No").status_code, 409)
        self.work()
        self.assertEqual(self.decide(analysis, "second", action="reject", comment="No").status_code, 409)
        self.assertEqual(self.get(analysis).json()["status"], "completed")

    def test_without_a_recommendation_the_expert_has_to_edit(self):
        self.start_application(FakeModel({**replies(), "PolicyOutput": TimeoutError()}))
        analysis = self.submit()
        response = self.decide(analysis, action="approve")
        self.assertEqual((response.status_code, response.json()["detail"]), (422, "outcome_required"))
        self.assertEqual(self.get(analysis).json()["status"], "awaiting_review")
        self.decide(analysis, action="edit", comment="By hand", outcome="deny")
        self.assertEqual(self.get(analysis).json()["decision"]["outcome"], "deny")

    def test_permissions(self):
        analysis, own = self.submit(), self.submit("expert")
        for response, status, detail in (
            (self.decide(analysis, "owner", action="approve"), 403, "reviewer_required"),
            (self.decide(own, "expert", action="approve"), 403, "own_claim"),
            (self.decide(analysis, "stranger", action="approve"), 404, "analysis_not_found"),
            (self.get(analysis, "stranger"), 404, "analysis_not_found"),
            (self.get(MISSING), 404, "analysis_not_found"),
            (self.get(analysis, "nobody"), 401, "session_required"),
            (self.client.post("/claims/analyses", json=BODY), 401, "session_required"),
            (self.client.get("/claims/analyses"), 401, "session_required"),
            (self.decide(analysis, "nobody", action="approve"), 401, "session_required"),
        ):
            self.assertEqual((response.status_code, response.json()["detail"]), (status, detail))
        self.assertEqual(self.decide(own, "second", action="approve").status_code, 202)

    def test_submitters_do_not_see_the_risk_signals(self):
        analysis = self.submit()
        self.decide(analysis, action="approve", comment="Internal note")
        for user, name in (("owner", analysis), ("expert", self.submit("expert"))):
            shown = self.get(name, user).json()
            self.assertEqual((shown["risks"], shown["recommendation"], shown["review"], shown["steps"]), (None, None, None, []))
        self.assertEqual(self.get(analysis, "owner").json()["decision"]["outcome"], "approve")
        self.assertTrue(self.get(analysis).json()["risks"]["risks"])

    def test_only_the_expert_is_told_that_the_insurer_does_not_know_the_policy_number(self):
        """The claim names a number and encloses a contract. The insurer has no contract with that number."""
        model = FakeModel()
        self.start_application(model, FakeTools(get_policy={"policy_number": "P-7", "found": False}, find_related_claims={"claims": []}))
        analysis = self.submit(policy_number="P-7")
        # The submitter reads what the model writes about the law, so no model may be given the exact reason.
        self.assertEqual(model.names, ["ClaimsOutput", "QuestionsOutput", "LegalOutput", "RisksOutput"])
        self.assertNotIn("policy_not_found", json.dumps(model.requests))
        expert = self.get(analysis).json()
        self.assertEqual((expert["coverage"]["status"], expert["coverage"]["reasons"], expert["coverage"]["contract"]),
                         ("undetermined", ["policy_not_found"], "none"))
        self.assertEqual((expert["recommendation"]["outcome"], expert["recommendation"]["reasons"][0]), ("request_information", "policy_not_found"))
        self.assertIn(("contract_for_unknown_policy", "high"), [(risk["kind"], risk["severity"]) for risk in expert["risks"]["risks"]])
        self.assertEqual([step["status"] for step in expert["steps"]], ["completed"] * 4)
        owner = self.get(analysis, "owner")
        self.assertEqual(owner.json()["coverage"], {**expert["coverage"], "reasons": ["contract_not_confirmed"]})
        # The list and the refused decision hold no reasons today. They are here in case that changes.
        for response in (owner, self.client.get("/claims/analyses", headers={"X-User": "owner"}),
                         self.decide(analysis, "owner", action="approve")):
            self.assertNotIn("policy_not_found", response.text)
            self.assertNotIn("contract_for_unknown_policy", response.text)
        self.decide(analysis, action="approve")
        decided = self.get(analysis, "owner")
        self.assertEqual(decided.json()["decision"]["outcome"], "request_information")
        self.assertNotIn("policy_not_found", decided.text)

    def test_lists(self):
        first, second = self.submit(), self.submit("stranger")
        self.decide(first, action="approve")

        def listed(user, query=""):
            return [item["id"] for item in self.client.get(f"/claims/analyses{query}", headers={"X-User": user}).json()["analyses"]]
        self.assertEqual(listed("expert"), [second, first])
        self.assertEqual(listed("owner"), [first])
        self.assertEqual(listed("expert", "?status=awaiting_review"), [second])
        self.assertEqual(self.client.get("/claims/analyses?status=x", headers={"X-User": "expert"}).status_code, 422)

    def test_invalid_input_is_refused(self):
        for changes in ({"description": " "}, {"description": "a\u0000b"}, {"documents": [{"name": "a", "text": ""}]}, {"language": "de"},
                        {"unknown": 1}, {"policy_text": "x" * 100_000, "documents": [{"name": "a", "text": "y" * 60_000}]}):
            response = self.client.post("/claims/analyses", json={**BODY, **changes}, headers={"X-User": "owner"})
            self.assertEqual(response.status_code, 422, str(changes)[:80])
        analysis = self.submit()
        for body in ({"action": "approve", "outcome": "deny"}, {"action": "pay"}, {}, {"action": "edit", "comment": "x", "outcome": "deny", "amount": 5},
                     {"action": "edit", "comment": "x", "outcome": "approve", "amount": -5, "currency": "AZN"}):
            self.assertEqual(self.decide(analysis, **body).status_code, 422, body)


class InterruptedWorkTests(RouteCase):
    def test_a_saved_decision_is_finished_later(self):
        analysis = self.submit()
        with patch.object(self.workflow, "resume", side_effect=ConnectionError), self.assertRaises(ConnectionError):
            self.decide(analysis, action="approve")
        shown = self.get(analysis).json()
        self.assertEqual((shown["status"], shown["decision"], shown["job"]), ("finalizing", None, {"status": "pending", "attempts": 1}))
        self.assertEqual(shown["review"]["action"], "approve")
        self.assertEqual(self.decide(analysis, "second", action="reject", comment="No").status_code, 409)
        self.handlers["review.recorded"](Delivery(self.repository.events[-1], attempt=2))
        self.assertEqual(self.get(analysis).json()["decision"]["outcome"], "approve")

    def test_a_started_analysis_waits_until_a_worker_takes_it(self):
        analysis = self.submit(work=False)
        self.assertEqual(self.get(analysis).json()["status"], "running")
        self.work()
        self.assertEqual(self.get(analysis).json()["status"], "awaiting_review")

    def test_a_broken_workflow_is_reported(self):
        analysis = self.submit(work=False)
        with patch.object(self.workflow, "run", side_effect=ConnectionError("claim text")), \
                self.assertLogs("App.modules.agents", "ERROR") as logs, self.assertRaises(Rejected):
            self.work(attempt=4, last=True)
        self.assertNotIn("claim text", str(logs.output))
        shown = self.get(analysis).json()
        self.assertEqual((shown["status"], shown["error"], shown["job"]), ("failed", "ConnectionError", {"status": "failed", "attempts": 4}))
        self.assertIsNone(self.get(analysis, "owner").json()["error"])
        self.assertEqual(self.decide(analysis, action="approve").status_code, 409)


if __name__ == "__main__":
    unittest.main()
