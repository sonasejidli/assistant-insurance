"""The agents inside the complete application, switched off and on, with its relay and its worker."""

import contextlib
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import psycopg

from App import bootstrap, migrate, worker
from App.bootstrap import create_app
from App.modules.agents import module as agents
from App.modules.agents.application.ports import Unavailable
from App.modules.agents.infrastructure import process, settings
from App.modules.agents.infrastructure.llm.openrouter import OpenRouterAgentModel
from App.modules.agents.infrastructure.telemetry.logs import correlation
from App.modules.rag import module as rag
from tests.agents.broker import BrokerCase, wait_until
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
        # The API starts no background work of its own any more, so an unreachable database does not even show at the start.
        with self.assertNoLogs("App.modules.agents", "ERROR"), TestClient(create_app()) as client:
            self.assertEqual(client.post("/search", json={"question": "Hansı sənədlər lazımdır?"}).status_code, 200)


class Correlations(logging.Handler):
    """Collects each log line of the agents with the id that was set while it was written."""

    def __init__(self):
        super().__init__(logging.INFO)
        self.lines = []

    def emit(self, record):
        self.lines.append((record.getMessage(), correlation.get()))


@integration("DATABASE_TEST_URL")
@integration("RABBITMQ_TEST_URL")
class CompleteApplicationTests(DatabaseCase, BrokerCase):
    def setUp(self):
        super().setUp()
        use_fake_retriever(self)
        alive = Path(self.enterContext(tempfile.TemporaryDirectory())) / "alive"
        self.enterContext(patch.dict(os.environ, {**ENABLED, "WORKER_HEARTBEAT_FILE": str(alive)}))
        # Signal handlers belong to the main thread of a process, and here the processes are threads.
        self.enterContext(patch.object(process.signal, "signal"))

    def use_model(self, answers=None):
        model = FakeModel(answers)
        self.enterContext(patch.object(OpenRouterAgentModel, "generate", lambda _, system, content: model.generate(system, content)))
        return model

    def start_relay(self):
        """Return a function that stops the relay before the test ends."""
        relay = agents.EventRelay()
        return self.run_beside(relay.run, relay.loop.stop)

    def start_worker(self):
        claim_worker = bootstrap.create_worker()
        return self.run_beside(claim_worker.run, claim_worker.consumer.stop)

    def sign_in(self, client, email):
        client.cookies.clear()
        if client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 409:
            self.assertEqual(client.post("/auth/login", json={"email": email, "password": PASSWORD}).status_code, 200)

    def wait(self, client, analysis, *working):
        """Return the analysis once it has left the given statuses."""
        return wait_until(lambda: (shown := client.get(f"/claims/analyses/{analysis}").json())["status"] not in working and shown,
                          60, "The analysis did not move on")

    def migrate(self, *arguments):
        with patch.object(sys, "argv", ["migrate", *arguments]), patch("builtins.print"):
            migrate.main()

    def command(self, *arguments):
        """Run python -m App.worker with these arguments and return what it printed."""
        output = io.StringIO()
        with patch.object(sys, "argv", ["worker", *arguments]), contextlib.redirect_stdout(output):
            worker.main()
        return output.getvalue()

    def rows(self, query):
        with psycopg.connect(self.url) as db:
            return db.execute(query).fetchall()

    def test_from_the_claim_to_the_audit_trail(self):
        model, seen = self.use_model(), Correlations()
        self.start_relay()
        self.start_worker()
        with TestClient(create_app()) as client, self.assertLogs("App.modules.agents", "INFO") as logs:
            logging.getLogger("App.modules.agents").addHandler(seen)  # assertLogs takes it away again at the end
            self.sign_in(client, "expert@example.com")
            self.sign_in(client, "owner@example.com")
            started = client.post("/claims/analyses", json=BODY)
            self.assertEqual((started.status_code, started.json()["status"]), (202, "running"))
            analysis = started.json()["id"]
            waiting = self.wait(client, analysis, "running")
            self.assertEqual((waiting["status"], waiting["job"]), ("awaiting_review", {"status": "succeeded", "attempts": 1}))
            self.assertEqual(client.post(f"/claims/analyses/{analysis}/decision", json={"action": "approve"}).status_code, 403)
        steps = [(line, flow) for line, flow in seen.lines if line.startswith("agent_step")]
        self.assertEqual(len(steps), 4)
        # Every line written for this claim carries its id, in whichever thread the agent ran.
        self.assertEqual({flow for _, flow in steps}, {analysis})
        self.assertTrue(any(line.startswith("event_handled") and flow == analysis for line, flow in seen.lines))
        for private in ("Baku", "police", "123 45 67", "owner@example.com", "parked", self.broker_url, "test-key"):
            self.assertNotIn(private, str(logs.output))

        self.migrate("--grant-reviewer", " Expert@Example.com ")
        with TestClient(create_app()) as client:  # a new API process continues with the paused analysis
            self.sign_in(client, "expert@example.com")
            shown = client.get(f"/claims/analyses/{analysis}").json()
            self.assertEqual((shown["status"], shown["decision"]), ("awaiting_review", None))
            self.assertEqual(shown["legal"]["findings"][0]["sources"][0]["law_number"], "1-Q")
            # This application has no insurer's system, so no record states the period of the contract and nothing is
            # recommended: the expert sets the outcome and the amount. Before, the terms read in the text led to a
            # recommendation to approve, and the expert accepted it.
            self.assertEqual((shown["coverage"]["reasons"], shown["recommendation"]["outcome"]), (["policy_period_unknown"], None))
            self.assertEqual(client.post(f"/claims/analyses/{analysis}/decision", json={"action": "approve", "comment": "Checked"}).status_code, 422)
            decided = client.post(f"/claims/analyses/{analysis}/decision", json={
                "action": "edit", "comment": "Checked", "outcome": "approve", "amount": "1200.50", "currency": "AZN"})
            self.assertEqual((decided.status_code, decided.json()["status"], decided.json()["decision"]), (202, "finalizing", None))
            done = self.wait(client, analysis, "finalizing")
            self.assertEqual((done["status"], done["decision"]["amount"], done["job"]),
                             ("completed", "1200.50", {"status": "succeeded", "attempts": 1}))
        self.assertEqual(len(model.requests), 5)
        self.assertEqual(self.rows("SELECT action, reviewer, comment, decided_at IS NOT NULL FROM claim_reviews"),
                         [("edit", "expert@example.com", "Checked", True)])
        # The claim text is not kept a second time after the decision.
        wait_until(lambda: self.rows("SELECT count(*) FROM checkpoints") == [(0,)])
        wait_until(lambda: self.rows("SELECT count(*) FROM outbox_events WHERE published_at IS NULL") == [(0,)])
        self.assertEqual(self.rows("SELECT type, correlation_id = aggregate_id, aggregate_id FROM outbox_events ORDER BY occurred_at"),
                         [(name, True, analysis) for name in ("claim.submitted", "review.required", "review.recorded", "decision.finalized")])
        self.assertEqual(self.rows("SELECT consumer FROM processed_events ORDER BY consumer"), [("analysis",), ("finalization",)])
        self.assertNotIn("Baku", str(self.rows("SELECT payload FROM outbox_events")))

        status = json.loads(self.command("status"))
        self.assertEqual({name: status[name] for name in ("outbox_waiting", "queue_depth", "retry_count", "dlq_size")},
                         {"outbox_waiting": 0, "queue_depth": 0, "retry_count": 0, "dlq_size": 0})
        self.assertIn('"dead_letters": []', self.command("dlq", "list", "--queue", "analysis"))
        self.assertEqual(self.command("dlq", "replay"), "analysis: 0 sent again\nfinalization: 0 sent again\n")
        self.command("health")

    def test_a_claim_waits_until_the_relay_and_a_worker_run(self):
        self.use_model()
        with TestClient(create_app()) as client:
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            time.sleep(0.5)
            shown = client.get(f"/claims/analyses/{analysis}").json()
            self.assertEqual((shown["status"], shown["job"]), ("running", {"status": "pending", "attempts": 0}))
            self.assertEqual(self.rows("SELECT type, published_at FROM outbox_events"), [("claim.submitted", None)])
            with self.assertRaisesRegex(SystemExit, "No sign of life"):
                self.command("health")
            self.start_relay()
            self.start_worker()
            self.assertEqual(self.wait(client, analysis, "running")["status"], "awaiting_review")
        self.command("health")

    def test_after_a_restore_an_analysis_whose_event_was_delivered_long_ago_runs_again(self):
        """The copy says that the event was published and the analysis runs. The queue delivered it before the loss."""
        self.use_model()
        with TestClient(create_app()) as client:
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            with psycopg.connect(self.url) as db:
                db.execute("UPDATE outbox_events SET published_at = now()")
            self.start_relay()
            self.start_worker()
            time.sleep(1)
            self.assertEqual(client.get(f"/claims/analyses/{analysis}").json()["status"], "running")

            self.assertEqual(self.command("republish"), "1 events of unfinished analyses will be published again\n")
            self.assertEqual(self.wait(client, analysis, "running")["status"], "awaiting_review")
        # Nothing is left to send, and the analysis that waits for the expert is not started again.
        self.assertEqual(self.command("republish"), "0 events of unfinished analyses will be published again\n")
        self.assertEqual(self.rows("SELECT consumer FROM processed_events"), [("analysis",)])

    def test_a_decision_is_kept_while_everything_behind_the_api_is_away(self):
        self.use_model()
        stop_relay, stop_worker = self.start_relay(), self.start_worker()
        with TestClient(create_app()) as client:
            self.sign_in(client, "expert@example.com")
            self.sign_in(client, "second@example.com")
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            self.wait(client, analysis, "running")
            for email in ("expert@example.com", "second@example.com"):
                self.migrate("--grant-reviewer", email)
            stop_relay()
            stop_worker()

            # The API needs only the database. Here it cannot even reach a broker.
            with patch.dict(os.environ, {"RABBITMQ_URL": "amqp://user:secret@127.0.0.1:1/%2F"}):
                self.sign_in(client, "expert@example.com")
                decided = client.post(f"/claims/analyses/{analysis}/decision", json={"action": "reject", "comment": "Wrong contract"})
                self.assertEqual((decided.status_code, decided.json()["status"]), (202, "finalizing"))
                self.sign_in(client, "second@example.com")
                second = client.post(f"/claims/analyses/{analysis}/decision", json={"action": "approve"})
                self.assertEqual((second.status_code, second.json()["detail"]), (409, "not_awaiting_review"))
            time.sleep(0.5)
            self.assertEqual(self.rows("SELECT action, reviewer, comment FROM claim_reviews"),
                             [("reject", "expert@example.com", "Wrong contract")])
            self.assertEqual(self.rows("SELECT type, payload FROM outbox_events WHERE published_at IS NULL"),
                             [("review.recorded", {"action": "reject"})])
            self.assertEqual(client.get(f"/claims/analyses/{analysis}").json()["status"], "finalizing")

            self.start_relay()
            self.start_worker()
            done = self.wait(client, analysis, "finalizing")
            self.assertEqual((done["status"], done["decision"], done["review"]["comment"]), ("rejected", None, "Wrong contract"))

    def test_a_service_that_comes_back_is_tried_again_and_finished_agents_do_not_repeat(self):
        model = self.use_model({**replies(), "QuestionsOutput": [Unavailable("model"), Unavailable("model"), replies()["QuestionsOutput"]]})
        self.start_relay()
        self.start_worker()
        with TestClient(create_app()) as client, self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            done = self.wait(client, analysis, "running")
        self.assertEqual((done["status"], done["job"]), ("awaiting_review", {"status": "succeeded", "attempts": 3}))
        self.assertEqual(model.names, ["ClaimsOutput", "PolicyOutput", "QuestionsOutput", "QuestionsOutput", "QuestionsOutput",
                                       "LegalOutput", "RisksOutput"])
        self.assertEqual(sum("event_retry" in line for line in logs.output), 2)
        self.assertEqual(self.rows("SELECT type FROM outbox_events ORDER BY occurred_at"), [("claim.submitted",), ("review.required",)])

    def test_when_every_attempt_fails_the_case_still_reaches_the_expert(self):
        model = self.use_model({**replies(), "QuestionsOutput": Unavailable("model")})
        self.start_relay()
        self.start_worker()
        with TestClient(create_app()) as client, self.assertLogs("App.modules.agents", "WARNING"):
            self.sign_in(client, "owner@example.com")
            analysis = client.post("/claims/analyses", json=BODY).json()["id"]
            done = self.wait(client, analysis, "running")
        self.assertEqual((done["status"], done["job"]), ("awaiting_review", {"status": "succeeded", "attempts": 4}))
        self.assertEqual(self.rows("SELECT state->'recommendation'->'reasons' FROM claim_analyses"), [(["legal_agent_failed"],)])
        self.assertEqual((model.names.count("ClaimsOutput"), model.names.count("QuestionsOutput")), (1, 4))
        self.assertEqual(json.loads(self.command("status"))["dlq_size"], 0)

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
