"""The circuit breaker, the services behind it, and which failures count as temporary."""

from types import SimpleNamespace
import unittest

import httpx2
from openrouter.errors import NoResponseError

from App.modules.agents.application.ports import ModelReply, ToolFailed, Unavailable
from App.modules.agents.domain.state import AnalysisState
from App.modules.agents.infrastructure.llm.openrouter import temporary
from App.modules.agents.infrastructure.mcp.gateway import unreachable
from App.modules.agents.infrastructure.rag.legal_search import RagLegalSearch
from App.modules.agents.infrastructure.resilience.breaker import CircuitBreaker
from App.modules.agents.infrastructure.resilience.guarded import GuardedModel, GuardedSearch, GuardedTools, Services
from App.shared.application.errors import ServiceUnavailable
from tests.agents.support import CLAIM, HIT, FakeModel, FakeSearch, FakeTools, make_team, replies


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Service:
    """Fails with the queued errors, then answers."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, value="ok"):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return value


def down(count):
    return [Unavailable("model") for _ in range(count)]


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.breaker = CircuitBreaker("model", lambda: 3, lambda: 30.0, self.clock)

    def fail(self, service, times=1):
        for _ in range(times):
            with self.assertRaises(Unavailable):
                self.breaker.call(service)

    def test_calls_pass_while_the_service_answers(self):
        service = Service()
        self.assertEqual(self.breaker.call(service, "x"), "x")
        self.assertEqual(self.breaker.call(service, value="y"), "y")
        self.assertEqual(self.breaker.retry_after(), 0)

    def test_it_opens_after_failures_in_a_row_and_then_leaves_the_service_alone(self):
        service = Service(*down(9))
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.fail(service, 3)
        self.assertIn("circuit_open service=model", logs.output[0])
        self.assertEqual((service.calls, self.breaker.retry_after()), (3, 30))
        with self.assertRaises(Unavailable) as refused:
            self.breaker.call(service)
        # The service was not called, and the caller learns how long to stay away.
        self.assertEqual((service.calls, refused.exception.service, refused.exception.retry_after), (3, "model", 30))
        self.clock.now += 12
        self.fail(service, 5)
        self.assertEqual((service.calls, self.breaker.retry_after()), (3, 18))

    def test_an_answer_in_between_starts_the_count_again(self):
        service = Service(*down(2), ValueError("refused"), *down(2))
        self.fail(service, 2)
        with self.assertRaises(ValueError):
            self.breaker.call(service)
        self.fail(service, 2)
        self.assertEqual(self.breaker.retry_after(), 0)
        self.assertEqual(self.breaker.call(service), "ok")

    def test_after_the_pause_one_call_tests_the_service_and_its_success_closes_the_circuit(self):
        service = Service(*down(3))
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.fail(service, 3)
        self.clock.now += 30
        self.assertEqual(self.breaker.retry_after(), 0)
        with self.assertLogs("App.modules.agents", "WARNING") as logs:
            self.assertEqual(self.breaker.call(service), "ok")
        self.assertIn("circuit_closed", logs.output[0])
        self.assertEqual((service.calls, self.breaker.retry_after(), self.breaker.failures), (4, 0, 0))

    def test_a_failed_test_opens_it_for_another_full_pause(self):
        service = Service(*down(4))
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.fail(service, 3)
            self.clock.now += 31
            self.fail(service)
        self.assertEqual((service.calls, self.breaker.retry_after()), (4, 30))
        self.fail(service)
        self.assertEqual(service.calls, 4)

    def test_only_one_call_tests_at_a_time(self):
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.fail(Service(*down(3)), 3)
        self.clock.now += 30
        seen = []

        def slow():
            # While the test call runs, a second caller is refused and told to stay away for a full pause.
            with self.assertRaises(Unavailable) as refused:
                self.breaker.call(Service())
            seen.append((refused.exception.retry_after, self.breaker.retry_after()))
            return "ok"
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.assertEqual(self.breaker.call(slow), "ok")
        self.assertEqual(seen, [(30, 1.0)])
        self.assertEqual(self.breaker.call(Service()), "ok")

    def test_a_stop_during_the_test_call_lets_the_next_call_test(self):
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.fail(Service(*down(3)), 3)
        self.clock.now += 30
        with self.assertRaises(KeyboardInterrupt):
            self.breaker.call(Service(KeyboardInterrupt()))
        with self.assertLogs("App.modules.agents", "WARNING"):
            self.assertEqual(self.breaker.call(Service()), "ok")


class GuardedServiceTests(unittest.TestCase):
    def breaker(self, threshold=2):
        return CircuitBreaker("x", lambda: threshold, lambda: 30.0, Clock())

    def test_the_guards_pass_calls_and_results_through(self):
        model, tools, search = FakeModel(), FakeTools(get_policy={"text": "x"}), RagLegalSearch(FakeSearch(HIT))
        self.assertIsInstance(GuardedModel(model, self.breaker()).generate('"title": "RisksOutput"', "{}"), ModelReply)
        self.assertEqual(GuardedTools(tools, self.breaker()).call("policy", "get_policy", {"policy_number": "P1"}), {"text": "x"})
        self.assertEqual(tools.calls, [("policy", "get_policy", {"policy_number": "P1"})])
        self.assertEqual(len(GuardedSearch(search, self.breaker()).find("question", 5)), 1)

    def test_a_model_that_keeps_failing_is_no_longer_called(self):
        model = FakeModel({"RisksOutput": Unavailable("model")})
        guarded = GuardedModel(model, self.breaker())
        with self.assertLogs("App.modules.agents", "WARNING"):
            for _ in range(5):
                with self.assertRaises(Unavailable):
                    guarded.generate('"title": "RisksOutput"', "{}")
        self.assertEqual(len(model.requests), 2)

    def test_an_error_of_a_tool_is_an_answer_and_does_not_open_the_circuit(self):
        guarded = GuardedTools(FakeTools(get_policy=ToolFailed("get_policy")), self.breaker())
        for _ in range(5):
            with self.assertRaises(ToolFailed):
                guarded.call("policy", "get_policy", {})
        self.assertEqual(guarded.circuit.retry_after(), 0)

    def test_work_waits_for_the_services_that_every_analysis_needs(self):
        model, search = self.breaker(1), self.breaker(1)
        services = Services(model, search)
        self.assertEqual((services.retry_after(), Services().retry_after()), (0, 0))
        with self.assertLogs("App.modules.agents", "WARNING"), self.assertRaises(Unavailable):
            search.call(Service(Unavailable("legal_search")))
        self.assertEqual(services.retry_after(), 30)

    def test_the_search_reports_an_unreachable_index_as_temporary(self):
        def broken(question, limit):
            raise ServiceUnavailable("The search service is temporarily unavailable.")
        with self.assertRaises(Unavailable) as raised:
            RagLegalSearch(broken).find("question", 5)
        self.assertEqual(raised.exception.service, "legal_search")
        with self.assertRaises(KeyError):
            RagLegalSearch(lambda question, limit: {}).find("question", 5)


class TemporaryFailureTests(unittest.TestCase):
    def test_which_model_failures_a_later_call_may_cure(self):
        for status in (408, 429, 500, 502, 503, 529):
            self.assertTrue(temporary(SimpleNamespace(status_code=status)), status)
        for status in (400, 401, 402, 403, 404, 422):
            self.assertFalse(temporary(SimpleNamespace(status_code=status)), status)
        for exc in (httpx2.ReadTimeout("x"), httpx2.ConnectError("x"), NoResponseError(), TimeoutError(), ConnectionResetError()):
            self.assertTrue(temporary(exc), type(exc).__name__)
        for exc in (ValueError("x"), KeyError("x"), SimpleNamespace(status_code=None), SimpleNamespace(status_code=True)):
            self.assertFalse(temporary(exc), exc)

    def test_which_tool_failures_mean_that_the_server_did_not_answer(self):
        request = httpx2.Request("POST", "https://mcp.example/mcp")
        def status(code):
            return httpx2.HTTPStatusError("x", request=request, response=httpx2.Response(code, request=request))
        for exc in (TimeoutError(), ConnectionRefusedError(), httpx2.ConnectError("x"), status(503),
                    ExceptionGroup("x", [TimeoutError(), ExceptionGroup("y", [httpx2.ReadTimeout("x")])])):
            self.assertTrue(unreachable(exc), repr(exc))
        for exc in (ToolFailed("x"), ValueError("x"), status(401), status(404), ExceptionGroup("x", [TimeoutError(), ValueError()])):
            self.assertFalse(unreachable(exc), repr(exc))


class AgentFailureTests(unittest.TestCase):
    """What an agent does when a service is away: wait for another attempt, or go on without the finding."""

    def run_agent(self, name, state=None, *, tolerant, **parts):
        return make_team(**parts).run(name, "a1", state or AnalysisState(CLAIM), tolerant=tolerant)

    def test_an_unavailable_model_stops_the_agent_unless_this_is_the_last_attempt(self):
        with self.assertRaises(Unavailable):
            self.run_agent("claims", tolerant=False, model=FakeModel({**replies(), "ClaimsOutput": Unavailable("model")}))
        finding, step = self.run_agent("claims", tolerant=True, model=FakeModel({**replies(), "ClaimsOutput": Unavailable("model")}))
        self.assertEqual((finding, step.status, step.error), (None, "failed", "Unavailable"))

    def test_other_failures_are_recorded_at_once(self):
        finding, step = self.run_agent("claims", tolerant=False, model=FakeModel({**replies(), "ClaimsOutput": ValueError("x")}))
        self.assertEqual((finding, step.status, step.error), (None, "failed", "ValueError"))

    def test_the_risk_agent_does_not_turn_an_unavailable_service_into_a_risk_too_early(self):
        facts, _ = self.run_agent("claims", tolerant=True)
        state = AnalysisState(CLAIM, facts=facts)
        model = FakeModel({**replies(), "RisksOutput": Unavailable("model")})
        with self.assertRaises(Unavailable):
            self.run_agent("risk", state, tolerant=False, model=model)
        finding, step = self.run_agent("risk", state, tolerant=True, model=model)
        self.assertIn("contradictions_not_checked", [risk.kind for risk in finding.risks])
        self.assertEqual((step.status, step.error), ("completed", "Unavailable"))


if __name__ == "__main__":
    unittest.main()
