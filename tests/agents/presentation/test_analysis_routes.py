"""The claim analysis routes with storage in memory."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from App.modules.agents.application.use_cases.analyze_claim import AnalyzeClaim
from App.modules.agents.application.use_cases.approve_decision import ApproveDecision
from App.modules.agents.application.use_cases.get_analysis import GetAnalysis
from App.modules.agents.application.use_cases.recover_analyses import RecoverAnalyses
from App.modules.agents.presentation.routes import AnalysisRoutes
from tests.agents.support import CLAIM, FakeModel, MemoryAnalyses, make_team, make_workflow, replies


BODY = {"description": CLAIM.description, "policy_text": CLAIM.policy_text, "language": "en",
        "documents": [{"name": item.name, "text": item.text} for item in CLAIM.documents]}
ACCOUNTS = {"owner": False, "stranger": False, "expert": True, "second": True}
MISSING = "0" * 32


class RouteCase(unittest.TestCase):
    def setUp(self):
        self.start_application()

    def start_application(self, model=None, background=lambda job: job()):
        self.repository = MemoryAnalyses()
        self.workflow = make_workflow(make_team(model or FakeModel()))
        self.analyze = AnalyzeClaim(self.repository, self.workflow, background)
        self.approve = ApproveDecision(self.repository, self.workflow)
        app = FastAPI()
        app.include_router(AnalysisRoutes(self.analyze, GetAnalysis(self.repository), self.approve, self.account).router())
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    @staticmethod
    def account(request):
        name = request.headers.get("X-User")
        if name not in ACCOUNTS:
            raise HTTPException(401, "session_required")
        return SimpleNamespace(email=f"{name}@example.com", reviewer=ACCOUNTS[name])

    def submit(self, user="owner", **changes):
        response = self.client.post("/claims/analyses", json={**BODY, **changes}, headers={"X-User": user})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    def get(self, analysis_id, user="expert"):
        return self.client.get(f"/claims/analyses/{analysis_id}", headers={"X-User": user})

    def decide(self, analysis_id, user="expert", **body):
        return self.client.post(f"/claims/analyses/{analysis_id}/decision", json=body, headers={"X-User": user})


class AnalysisRouteTests(RouteCase):
    def test_nothing_takes_effect_before_the_expert_approves(self):
        analysis = self.submit()
        waiting = self.get(analysis).json()
        self.assertEqual((waiting["status"], waiting["decision"], waiting["review"]), ("awaiting_review", None, None))
        self.assertEqual((waiting["recommendation"]["outcome"], waiting["recommendation"]["amount"]), ("approve", "1200.50"))
        response = self.decide(analysis, action="approve", comment="Checked")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        done = response.json()
        self.assertEqual((done["status"], done["decision"]["outcome"], done["decision"]["amount"]), ("completed", "approve", "1200.50"))
        self.assertEqual((done["review"]["reviewer"], done["review"]["comment"]), ("expert@example.com", "Checked"))
        self.assertTrue(done["review"]["decided_at"])

    def test_the_answer_does_not_wait_for_the_agents(self):
        jobs = []
        self.start_application(background=jobs.append)
        analysis = self.submit()
        self.assertEqual(self.get(analysis).json()["status"], "running")
        self.assertEqual(self.decide(analysis, action="approve").status_code, 409)
        jobs.pop()()
        self.assertEqual(self.get(analysis).json()["status"], "awaiting_review")

    def test_reject_and_edit(self):
        analysis = self.submit()
        self.assertEqual(self.decide(analysis, action="reject").json()["detail"], "comment_required")
        rejected = self.decide(analysis, action="reject", comment="Wrong contract").json()
        self.assertEqual((rejected["status"], rejected["decision"]), ("rejected", None))
        edited = self.decide(self.submit(), action="edit", comment="Part", outcome="approve", amount="300.00", currency="AZN").json()
        self.assertEqual((edited["status"], edited["decision"]["amount"]), ("completed", "300.00"))

    def test_a_case_is_decided_once(self):
        analysis = self.submit()
        self.assertEqual(self.decide(analysis, action="approve").status_code, 200)
        self.assertEqual(self.decide(analysis, "second", action="reject", comment="No").status_code, 409)
        self.assertEqual(self.get(analysis).json()["status"], "completed")

    def test_without_a_recommendation_the_expert_has_to_edit(self):
        self.start_application(FakeModel({**replies(), "PolicyOutput": TimeoutError()}))
        analysis = self.submit()
        response = self.decide(analysis, action="approve")
        self.assertEqual((response.status_code, response.json()["detail"]), (422, "outcome_required"))
        self.assertEqual(self.get(analysis).json()["status"], "awaiting_review")
        self.assertEqual(self.decide(analysis, action="edit", comment="By hand", outcome="deny").json()["decision"]["outcome"], "deny")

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
        self.assertEqual(self.decide(own, "second", action="approve").status_code, 200)

    def test_submitters_do_not_see_the_risk_signals(self):
        analysis = self.submit()
        self.decide(analysis, action="approve", comment="Internal note")
        for user, name in (("owner", analysis), ("expert", self.submit("expert"))):
            shown = self.get(name, user).json()
            self.assertEqual((shown["risks"], shown["recommendation"], shown["review"], shown["steps"]), (None, None, None, []))
        self.assertEqual(self.get(analysis, "owner").json()["decision"]["outcome"], "approve")
        self.assertTrue(self.get(analysis).json()["risks"]["risks"])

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
    def recover(self):
        RecoverAnalyses(self.repository, lambda job: job(), self.analyze, self.approve)()

    def test_a_saved_decision_is_finished_later(self):
        analysis = self.submit()
        with patch.object(self.workflow, "resume", side_effect=ConnectionError), self.assertLogs("App.modules.agents", "ERROR"):
            response = self.decide(analysis, action="approve").json()
        self.assertEqual((response["status"], response["decision"]), ("finalizing", None))
        self.assertEqual(self.decide(analysis, "second", action="reject", comment="No").status_code, 409)
        self.recover()
        self.assertEqual(self.get(analysis).json()["decision"]["outcome"], "approve")

    def test_a_started_analysis_is_continued(self):
        self.start_application(background=lambda job: None)
        analysis = self.submit()
        self.recover()
        self.assertEqual(self.get(analysis).json()["status"], "awaiting_review")

    def test_a_broken_workflow_is_reported(self):
        with patch.object(self.workflow, "run", side_effect=ConnectionError("claim text")), self.assertLogs("App.modules.agents", "ERROR") as logs:
            analysis = self.submit()
        self.assertNotIn("claim text", str(logs.output))
        shown = self.get(analysis).json()
        self.assertEqual((shown["status"], shown["error"]), ("failed", "ConnectionError"))
        self.assertEqual(self.decide(analysis, action="approve").status_code, 409)


if __name__ == "__main__":
    unittest.main()
