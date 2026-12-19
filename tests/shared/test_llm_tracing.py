"""Traces of agent runs for Langfuse: what is sent, what is replaced, and that they stay apart from the other telemetry."""

from contextlib import nullcontext
import importlib.util
import logging
import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from App.shared.infrastructure import llm_tracing, telemetry
from tests.telemetry import TelemetryCase


KEYS = {"LANGFUSE_TRACING_ENABLED": "true", "LANGFUSE_PUBLIC_KEY": "pk-lf-test", "LANGFUSE_SECRET_KEY": "sk-lf-test"}
OFF = {"LANGFUSE_TRACING_ENABLED": "", "LANGFUSE_CAPTURE_CONTENT": "", "LANGFUSE_SAMPLE_RATE": "", "LANGFUSE_BASE_URL": "",
       "LANGFUSE_HOST": ""}
PRIVATE = ("car park", "Baku", "050 123 45 67", "owner@example.com", "1 200,50", "police", "racing", "Police report")


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OFF))
        self.addCleanup(llm_tracing.close)

    def test_it_is_off_without_the_switch_the_keys_or_an_encrypted_connection(self):
        self.assertFalse(llm_tracing.enabled())
        for changes in ({"LANGFUSE_TRACING_ENABLED": "0"}, {"LANGFUSE_PUBLIC_KEY": ""}, {"LANGFUSE_SECRET_KEY": ""},
                        {"LANGFUSE_BASE_URL": "http://langfuse:3000"}, {"LANGFUSE_HOST": "http://langfuse:3000"}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**KEYS, **changes}):
                self.assertFalse(llm_tracing.enabled())
                self.assertIsNone(llm_tracing.client())
                self.assertEqual(llm_tracing.callbacks(), [])
                llm_tracing.record("ask", {"route": "ask"}, [("bm25", {"latency_ms": 2})])  # does nothing
        with patch.dict(os.environ, {**KEYS, "LANGFUSE_BASE_URL": "https://langfuse.example.com"}):
            self.assertTrue(llm_tracing.enabled())
        with patch.dict(os.environ, KEYS):
            self.assertTrue(llm_tracing.enabled())

    def test_content_stays_off_until_it_is_switched_on_separately(self):
        with patch.dict(os.environ, KEYS):
            self.assertFalse(llm_tracing.capture_content())
            with patch.dict(os.environ, {"LANGFUSE_CAPTURE_CONTENT": "1"}):
                self.assertTrue(llm_tracing.capture_content())

    def test_the_share_of_traces_is_between_nothing_and_all(self):
        self.assertEqual(llm_tracing.sample_rate(), 1.0)
        with patch.dict(os.environ, {"LANGFUSE_SAMPLE_RATE": "0.25"}):
            self.assertEqual(llm_tracing.sample_rate(), 0.25)
        for wrong in ("2", "-0.1", "half"):
            with self.subTest(wrong=wrong), patch.dict(os.environ, {"LANGFUSE_SAMPLE_RATE": wrong}), self.assertRaises(ValueError):
                llm_tracing.sample_rate()

    def test_a_failure_to_start_tracing_never_stops_the_work(self):
        with patch.dict(os.environ, KEYS), patch.object(llm_tracing, "client", side_effect=RuntimeError("no package")), \
                self.assertLogs("App.shared", "WARNING"):
            self.assertEqual(llm_tracing.callbacks(), [])


class MaskTests(unittest.TestCase):
    STATE = {"analysis_id": "a1", "submission": {"description": "My car was hit in Baku. Call 050 123 45 67."},
             "steps": [{"agent": "claims"}]}
    METADATA = {"langgraph_node": "claims_agent", "langgraph_step": 2, "ls_model_name": "liquid/lfm-3-1.7b:free",
                "ls_temperature": 0.0, "tags": ["claim-analysis"], "thread_id": "a1", "note": "Əli Məmmədov called",
                "langgraph_node_x": "x"}

    def setUp(self):
        self.enterContext(patch.dict(os.environ, OFF))

    def test_without_content_only_technical_entries_keep_their_value(self):
        self.assertEqual(llm_tracing.mask(data=self.STATE), {"analysis_id": "a1", "submission": "[hidden]", "steps": "[hidden]"})
        self.assertEqual(llm_tracing.mask(data=self.METADATA), {
            "langgraph_node": "claims_agent", "langgraph_step": 2, "ls_model_name": "liquid/lfm-3-1.7b:free",
            "ls_temperature": 0.0, "tags": ["claim-analysis"], "thread_id": "a1", "note": "[hidden]", "langgraph_node_x": "[hidden]"})
        for content in ("My car was hit", ["a prompt"], [{"role": "user", "content": "text"}], 5, object()):
            with self.subTest(content=content):
                self.assertEqual(llm_tracing.mask(data=content), "[hidden]")
        self.assertIsNone(llm_tracing.mask(data=None))

    def test_a_technical_entry_with_an_unusual_value_is_replaced_too(self):
        """Somebody could put text under a technical name."""
        for value in ("x" * 81, "Əli Məmmədov: +994 50 123 45 67\nsecond line", {"nested": "text"}, ["a"] * 11, [1, 2], ["ok", {"a": 1}]):
            with self.subTest(value=value):
                self.assertEqual(llm_tracing.mask(data={"langgraph_node": value}), {"langgraph_node": "[hidden]"})

    def test_with_content_identifiers_and_entries_about_a_person_are_replaced(self):
        text = ("Write to owner@example.com or call +994 50 123 45 67 or 050 123 45 67. Card 4169 7388 1234 5678, "
                "IBAN AZ21NABZ00000000137010001944, identity card AZE12345678, personal code 5ABC1D2. It cost 1 200,50 AZN.")
        with patch.dict(os.environ, {"LANGFUSE_CAPTURE_CONTENT": "true"}):
            masked = llm_tracing.mask(data={"messages": [{"role": "user", "content": text}], "claimant_name": "Əli Məmmədov",
                                            "contact": {"phone": "x"}, "submitted_by": "owner@example.com", "amount": 1200.5,
                                            "pages": (1, 2), "thing": object()})
        content = masked["messages"][0]["content"]
        for private in ("owner@example.com", "123 45 67", "4169", "5678", "00000000137010001944", "12345678", "5ABC1D2"):
            self.assertNotIn(private, content)
        self.assertIn("It cost 1 200,50 AZN.", content)
        self.assertEqual({key: masked[key] for key in ("claimant_name", "contact", "submitted_by", "amount", "pages", "thing")},
                         {"claimant_name": "[hidden]", "contact": "[hidden]", "submitted_by": "[hidden]", "amount": 1200.5,
                          "pages": [1, 2], "thing": "[hidden]"})
        self.assertEqual(masked["messages"][0]["role"], "user")

    def test_a_value_that_cannot_be_inspected_is_hidden(self):
        class Broken(dict):
            def items(self):
                raise RuntimeError("cannot be read")
        for content in ("", "true"):
            with self.subTest(content=content), patch.dict(os.environ, {"LANGFUSE_CAPTURE_CONTENT": content}):
                self.assertEqual(llm_tracing.mask(data=Broken(a=1)), "[hidden]")

    def test_a_trace_that_was_built_without_content_is_sent_as_it_is(self):
        client = Mock()
        seen = []
        client.start_observation.side_effect = lambda **kwargs: seen.append(llm_tracing.mask(data=kwargs["metadata"])) or Mock()
        with patch.object(llm_tracing, "client", return_value=client):
            llm_tracing.record("ask", {"route": "ask", "request_id": "r1", "latency_ms": 12.5}, [("bm25", {"hits": 5})])
        self.assertEqual(seen, [{"route": "ask", "request_id": "r1", "latency_ms": 12.5}])
        self.assertEqual(llm_tracing.mask(data={"route": "ask"}), {"route": "[hidden]"})  # and only inside that call


@unittest.skipUnless(importlib.util.find_spec("langfuse"), "The langfuse package is not installed")
class AgentRunTests(TelemetryCase):
    """A real LangGraph run of the agents with a model that is called through LangChain, as in production."""

    def setUp(self):
        super().setUp()
        for name in ("langfuse", "opentelemetry.exporter", "opentelemetry.sdk"):  # they report that the address is closed
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.CRITICAL)
        # The address is closed, so nothing leaves this computer. What would be sent is read from memory instead.
        self.enterContext(patch.dict(os.environ, {**OFF, **KEYS, "LANGFUSE_PUBLIC_KEY": f"pk-lf-{uuid4().hex}",
                                                  "LANGFUSE_BASE_URL": "https://127.0.0.1:1", "LANGFUSE_TIMEOUT": "1"}))
        self.addCleanup(llm_tracing.close)

    def sent(self):
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        memory = InMemorySpanExporter()
        llm_tracing.client()
        llm_tracing.state["provider"].add_span_processor(SimpleSpanProcessor(memory))
        return memory

    def run_analysis(self, analysis_id="a1"):
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
        from langchain_core.outputs import ChatGeneration, ChatResult
        from langgraph.checkpoint.memory import InMemorySaver

        from App.modules.agents.application.ports import ModelReply
        from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow
        from App.modules.agents.domain.state import AnalysisState
        from tests.agents.support import CLAIM, FakeModel, make_team

        answers = FakeModel()

        class Chat(BaseChatModel):
            @property
            def _llm_type(self):
                return "test"

            def _generate(self, messages, stop=None, run_manager=None, **kwargs):
                text = answers.generate(messages[0].content, messages[1].content).text
                usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text, usage_metadata=usage))])

        class Model:
            """What the OpenRouter adapter does: one call of a LangChain chat model inside the agent."""

            def generate(self, system, content):
                with telemetry.model_call("agents", "test", "test/model"):
                    reply = Chat().invoke([SystemMessage(content=system), HumanMessage(content=content)])
                return ModelReply(reply.text, 100, 20)

        saver = InMemorySaver()
        workflow = LangGraphWorkflow(make_team(Model()), lambda: nullcontext(saver), llm_tracing.callbacks)
        return workflow.run(analysis_id, AnalysisState(CLAIM))

    @staticmethod
    def text(spans):
        return " ".join(f"{span.name} {dict(span.attributes or {})}" for span in spans)

    def test_every_agent_and_every_model_call_is_traced_without_any_content(self):
        memory = self.sent()
        with telemetry.span("process claims.analysis", kind="consumer") as work:
            state = self.run_analysis()
        self.assertIsNotNone(state.recommendation)
        spans = memory.get_finished_spans()
        names = [span.name for span in spans]
        for agent in ("claims_agent", "policy_agent", "legal_agent", "risk_agent", "recommend", "claim_analysis"):
            self.assertIn(agent, names)
        generations = [span for span in spans if span.attributes.get("langfuse.observation.type") == "generation"]
        self.assertGreaterEqual(len(generations), 4)
        usage = generations[0].attributes["langfuse.observation.usage_details"]
        self.assertIn('"input": 100', usage)
        self.assertIn('"output": 20', usage)
        # The whole run belongs to the trace of the event that the worker handles.
        self.assertEqual({span.context.trace_id for span in spans}, {work.get_span_context().trace_id})
        sent = self.text(spans)
        for private in PRIVATE:
            self.assertNotIn(private, sent)
        self.assertIn("[hidden]", sent)
        self.assertIn("claims_agent", sent)
        self.assertIn("a1", sent)  # the id of the analysis groups the runs

    def test_the_two_kinds_of_telemetry_stay_apart(self):
        memory = self.sent()
        with telemetry.span("process claims.analysis", kind="consumer"):
            self.run_analysis()
        to_langfuse = {span.name for span in memory.get_finished_spans()}
        to_the_collector = {span.name for span in self.spans()}
        self.assertIn("llm test", to_the_collector)
        self.assertIn("process claims.analysis", to_the_collector)
        self.assertFalse(to_langfuse & {"llm test", "process claims.analysis", "postgres transaction"})
        self.assertFalse(to_the_collector & {"claims_agent", "claim_analysis"})
        self.assertFalse(any("langfuse" in key for span in self.spans() for key in (span.attributes or {})))

    def test_with_content_switched_on_identifiers_are_masked(self):
        with patch.dict(os.environ, {"LANGFUSE_CAPTURE_CONTENT": "1"}):
            memory = self.sent()
            self.run_analysis()
            sent = self.text(memory.get_finished_spans())
        self.assertIn("car park", sent)  # the text of the claim is there now
        for private in ("050 123 45 67", "123 45 67"):
            self.assertNotIn(private, sent)

    def test_a_share_of_nothing_sends_nothing_and_the_work_still_runs(self):
        with patch.dict(os.environ, {"LANGFUSE_SAMPLE_RATE": "0"}):
            memory = self.sent()
            self.assertIsNotNone(self.run_analysis().recommendation)
        self.assertEqual(memory.get_finished_spans(), ())

    def test_switched_off_nothing_is_created_and_the_work_is_as_before(self):
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": ""}):
            self.assertIsNotNone(self.run_analysis().recommendation)
            self.assertEqual(llm_tracing.state, {})


if __name__ == "__main__":
    unittest.main()
