"""The agents inside the complete application, switched off and on."""

import os
import sys
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import psycopg

from App import migrate
from App.bootstrap import create_app
from App.modules.agents.infrastructure import settings
from App.modules.agents.infrastructure.llm.openrouter import OpenRouterAgentModel
from App.modules.rag import module as rag
from tests.agents.database import DatabaseCase
from tests.agents.presentation.test_analysis_routes import BODY
from tests.agents.support import HIT, FakeModel, replies
from tests.integration import integration


ENABLED = {"AGENTS_ENABLED": "1", "OPENROUTER_API_KEY": "test-key", "AGENT_LLM_MODEL": "test/model", "MCP_SERVERS_FILE": "",
           "LEGAL_VERIFIED_RELEASE": "0"}
PASSWORD = "a valid password"


class FakeRetriever:
    chunks, documents = [HIT], []

    def search(self, *_args, **_kwargs):
        return [HIT], 1.0

    def close(self):
        pass


def use_fake_retriever(case):
    case.enterContext(patch.object(rag, "open_cache", return_value=None))
    case.enterContext(patch.object(rag.text_retriever, "TextRetriever", side_effect=lambda **_: FakeRetriever()))


class SwitchTests(unittest.TestCase):
    def setUp(self):
        use_fake_retriever(self)
        self.enterContext(patch.dict(os.environ, {**ENABLED, "DATABASE_URL": "postgresql://user:secret@127.0.0.1:1/none"}))

    def test_switched_off_there_are_no_routes_and_no_settings_are_needed(self):
        with patch.dict(os.environ, {"AGENTS_ENABLED": "", "OPENROUTER_API_KEY": "", "MCP_SERVERS_FILE": "missing.json"}):
            with TestClient(create_app()) as client:
                self.assertEqual(client.get("/claims/analyses").status_code, 404)
                self.assertFalse([path for path in client.get("/openapi.json").json()["paths"] if "claims" in path])

    def test_defaults(self):
        with patch.dict(os.environ):
            for name in ("AGENTS_ENABLED", "AGENT_EARLY_CLAIM_DAYS"):
                os.environ.pop(name, None)
            self.assertFalse(settings.enabled())
            self.assertEqual(settings.early_claim_days(), 30)
            for value, enabled in (("0", False), ("false", False), ("1", True)):
                os.environ["AGENTS_ENABLED"] = value
                self.assertEqual(settings.enabled(), enabled)
            os.environ["AGENT_EARLY_CLAIM_DAYS"] = "14"
            self.assertEqual(settings.early_claim_days(), 14)

    def test_wrong_settings_stop_the_start(self):
        for changes, error in (({"OPENROUTER_API_KEY": ""}, ValueError), ({"AGENT_WORKERS": "0"}, ValueError),
                               ({"AGENT_EARLY_CLAIM_DAYS": "-1"}, ValueError),
                               ({"MCP_SERVERS_FILE": "missing.json"}, FileNotFoundError)):
            with self.subTest(changes=changes), patch.dict(os.environ, changes), self.assertRaises(error), TestClient(create_app()):
                self.fail("The application started with wrong settings")

    def test_questions_keep_working_without_the_database(self):
        with self.assertLogs("App.modules.agents", "ERROR"), TestClient(create_app()) as client:
            self.assertEqual(client.post("/search", json={"question": "Hansı sənədlər lazımdır?"}).status_code, 200)


@integration("DATABASE_TEST_URL")
class CompleteApplicationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        use_fake_retriever(self)
        self.enterContext(patch.dict(os.environ, ENABLED))

    def use_model(self, answers=None):
        model = FakeModel(answers)
        self.enterContext(patch.object(OpenRouterAgentModel, "generate", lambda _, system, content: model.generate(system, content)))
        return model

    def sign_in(self, client, email):
        client.cookies.clear()
        if client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 409:
            self.assertEqual(client.post("/auth/login", json={"email": email, "password": PASSWORD}).status_code, 200)

    def wait(self, client, analysis):
        for _ in range(200):
            shown = client.get(f"/claims/analyses/{analysis}").json()
            if shown["status"] != "running":
                return shown
            time.sleep(0.05)
        self.fail("The analysis did not finish")

    def migrate(self, *arguments):
        with patch.object(sys, "argv", ["migrate", *arguments]), patch("builtins.print"):
            migrate.main()

    def test_from_the_claim_to_the_audit_trail(self):
        model = self.use_model()
        with TestClient(create_app()) as client, self.assertLogs("App.modules.agents", "INFO") as logs:
            self.sign_in(client, "expert@example.com")
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            self.wait(client, analysis)
            self.assertEqual(client.post(f"/claims/analyses/{analysis}/decision", json={"action": "approve"}).status_code, 403)
        self.assertEqual(sum("agent_step" in line for line in logs.output), 4)
        for private in ("Baku", "police", "123 45 67", "owner@example.com", "parked"):
            self.assertNotIn(private, str(logs.output))

        self.migrate("--grant-reviewer", " Expert@Example.com ")
        with TestClient(create_app()) as client:  # a new process continues the paused analysis
            self.sign_in(client, "expert@example.com")
            shown = client.get(f"/claims/analyses/{analysis}").json()
            self.assertEqual((shown["status"], shown["decision"]), ("awaiting_review", None))
            self.assertEqual(shown["legal"]["findings"][0]["sources"][0]["law_number"], "165-IVQ")
            done = client.post(f"/claims/analyses/{analysis}/decision", json={"action": "approve", "comment": "Checked"}).json()
            self.assertEqual((done["status"], done["decision"]["amount"]), ("completed", "1200.50"))
        self.assertEqual(len(model.requests), 5)
        with psycopg.connect(self.url) as db:
            self.assertEqual(db.execute("SELECT action, reviewer, comment, decided_at IS NOT NULL FROM claim_reviews").fetchall(),
                             [("approve", "expert@example.com", "Checked", True)])
            # The claim text is not kept a second time after the decision.
            self.assertEqual(db.execute("SELECT count(*) FROM checkpoints").fetchone(), (0,))

    def test_a_stopped_analysis_continues_at_the_next_start(self):
        self.use_model()
        with TestClient(create_app()) as client:
            self.sign_in(client, "owner@example.com")
            with patch("App.modules.agents.infrastructure.background.ThreadRunner.__call__"):
                analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            self.assertEqual(client.get(f"/claims/analyses/{analysis}").json()["status"], "running")
        with TestClient(create_app()) as client:
            self.sign_in(client, "owner@example.com")
            self.assertEqual(self.wait(client, analysis)["status"], "awaiting_review")

    def test_reviewers_are_managed_by_command(self):
        with TestClient(create_app()) as client:
            self.sign_in(client, "expert@example.com")

        def reviewers():
            with psycopg.connect(self.url) as db:
                return [email for email, in db.execute("SELECT email FROM accounts WHERE reviewer")]
        self.assertEqual(reviewers(), [])
        self.migrate("--grant-reviewer", "expert@example.com")
        self.assertEqual(reviewers(), ["expert@example.com"])
        self.migrate("--revoke-reviewer", "expert@example.com")
        self.assertEqual(reviewers(), [])
        with self.assertRaisesRegex(SystemExit, "no such account"):
            self.migrate("--grant-reviewer", "unknown@example.com")


if __name__ == "__main__":
    unittest.main()
