"""The adapter of the agents for the model provider, against a server that speaks the provider's protocol."""

import json
import os
import unittest
from unittest.mock import patch

from App.modules.agents.application.ports import Unavailable
from App.modules.agents.infrastructure import settings
from App.modules.agents.infrastructure.llm.openrouter import OpenRouterAgentModel
from tests.smoke.model_stub import REPLIES, Stub
from tests.telemetry import TelemetryCase, total


SYSTEM = 'Answer as JSON for this schema: {"title": "ClaimsOutput"}'


class AdapterTests(TelemetryCase):
    def serve(self, **options):
        stub = Stub(**options).start()
        self.addCleanup(stub.server_close)
        self.addCleanup(stub.shutdown)
        self.enterContext(patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key", "AGENT_LLM_MODEL": "test/model",
                                                  "OPENROUTER_API_BASE": stub.url, "AGENT_LLM_TIMEOUT_MS": "5000"}))
        return stub

    def calls(self, outcome):
        return total("llm.requests", outcome=outcome, module="agents")

    def test_a_reply_comes_back_with_its_token_counts(self):
        stub, before = self.serve(), self.calls("ok")
        reply = OpenRouterAgentModel().generate(SYSTEM, "a claim")
        self.assertEqual(json.loads(reply.text), REPLIES["ClaimsOutput"])
        self.assertEqual((reply.input_tokens, reply.output_tokens), (100, 20))
        self.assertEqual(stub.seen, ["ClaimsOutput"])
        self.assertEqual(self.calls("ok") - before, 1)

    def test_a_failure_of_the_provider_can_be_tried_again_and_a_refusal_cannot(self):
        self.serve(failures=[503, 429, 402])
        before = self.calls("error")
        for _ in range(2):
            with self.assertRaises(Unavailable) as raised:
                OpenRouterAgentModel().generate(SYSTEM, "a claim with the number 050 123 45 67")
            self.assertNotIn("050", str(raised.exception))
        with self.assertRaises(Exception) as raised:
            OpenRouterAgentModel().generate(SYSTEM, "a claim")
        self.assertNotIsInstance(raised.exception, Unavailable)
        self.assertEqual(self.calls("error") - before, 3)

    def test_a_provider_that_does_not_answer_in_time_can_be_tried_again(self):
        self.serve(delay=3)
        with patch.dict(os.environ, {"AGENT_LLM_TIMEOUT_MS": "500"}), self.assertRaises(Unavailable):
            OpenRouterAgentModel().generate(SYSTEM, "a claim")


class AddressTests(unittest.TestCase):
    def address(self, value):
        with patch.dict(os.environ, {"OPENROUTER_API_BASE": value}):
            return settings.model_url()

    def test_without_a_setting_the_provider_itself_is_asked(self):
        self.assertIsNone(self.address(""))

    def test_claims_leave_the_network_over_https_only(self):
        self.assertEqual(self.address("https://gateway.example.com/api/v1"), "https://gateway.example.com/api/v1")
        self.assertEqual(self.address("http://model:8080/api/v1"), "http://model:8080/api/v1")
        self.assertEqual(self.address("http://127.0.0.1:9000/api/v1"), "http://127.0.0.1:9000/api/v1")
        for value in ("http://gateway.example.com/api/v1", "ftp://model/api", "gateway.example.com", "http://10.0.0.5/api/v1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.address(value)
        with patch.dict(os.environ, {"OPENROUTER_API_BASE": "http://gateway.example.com", "OPENROUTER_API_KEY": "k",
                                     "AGENT_LLM_MODEL": "m"}), self.assertRaises(ValueError):
            settings.check()


if __name__ == "__main__":
    unittest.main()
