"""The graph: order of the agents, the pause for the expert, and every way to continue."""

from contextlib import nullcontext
from datetime import datetime, timezone
from decimal import Decimal
from typing import TypedDict
import unittest

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from App.modules.agents.domain.decision import InvalidReview, Review
from App.modules.agents.domain.state import AnalysisState
from App.modules.agents.infrastructure.graph import checkpoints
from App.modules.agents.infrastructure.graph.workflow import LangGraphWorkflow, WorkflowInterrupted
from tests.agents.support import CLAIM, HIT, FakeModel, make_team, replies
from tests.agents.database import DatabaseCase
from tests.integration import integration


class Stopped(BaseException):
    """The process dies. Unlike an exception, nothing in the application may handle this."""


def review(action, comment="", **changes):
    return Review(action, "expert@example.com", datetime(2026, 6, 1, 12, tzinfo=timezone.utc), comment, **changes)


class WorkflowBehaviour:
    """Every checkpointer has to pass these. Each workflow object stands for a new process."""

    def workflow(self, model=None, **parts):
        self.model = model or FakeModel()
        return LangGraphWorkflow(make_team(self.model, **parts), self.open_checkpoints)

    def test_the_agents_run_in_order_and_the_graph_waits(self):
        steps = []
        state = self.workflow(log=lambda _, step: steps.append(step.agent)).run("a1", AnalysisState(CLAIM))
        self.assertEqual(steps, ["claims", "policy", "legal", "risk"])
        self.assertEqual((state.recommendation.outcome, state.recommendation.amount), ("approve", Decimal("1200.50")))
        self.assertEqual((state.review, state.decision), (None, None))
        self.assertEqual([step.agent for step in state.steps], steps)

    def test_approval_after_a_restart(self):
        self.workflow().run("a1", AnalysisState(CLAIM))
        state = self.workflow().resume("a1", review("approve"))
        self.assertEqual((state.decision.outcome, state.decision.amount, state.decision.currency), ("approve", Decimal("1200.50"), "AZN"))
        self.assertEqual(state.review, review("approve"))
        self.assertEqual(self.model.requests, [])  # no agent ran again

    def test_rejection_ends_without_a_decision(self):
        self.workflow().run("a1", AnalysisState(CLAIM))
        state = self.workflow().resume("a1", review("reject", "Wrong contract"))
        self.assertEqual((state.decision, state.review.comment), (None, "Wrong contract"))

    def test_an_edit_replaces_the_recommendation(self):
        self.workflow().run("a1", AnalysisState(CLAIM))
        state = self.workflow().resume("a1", review("edit", "Part of it", outcome="approve", amount=Decimal("300.00"), currency="AZN"))
        self.assertEqual((state.decision.outcome, state.decision.amount), ("approve", Decimal("300.00")))
        self.assertEqual(state.recommendation.amount, Decimal("1200.50"))

    def test_running_again_keeps_waiting(self):
        first = self.workflow().run("a1", AnalysisState(CLAIM))
        self.assertEqual(self.workflow().run("a1", AnalysisState(CLAIM)), first)
        self.assertEqual(self.model.requests, [])

    def test_a_second_review_changes_nothing(self):
        self.workflow().run("a1", AnalysisState(CLAIM))
        first = self.workflow().resume("a1", review("approve"))
        self.assertEqual(self.workflow().resume("a1", review("reject", "Too late")), first)

    def test_finished_agents_are_not_repeated_after_a_crash(self):
        with self.assertRaises(Stopped):
            self.workflow(FakeModel({**replies(), "QuestionsOutput": Stopped()})).run("a1", AnalysisState(CLAIM))
        state = self.workflow().run("a1", AnalysisState(CLAIM))
        self.assertEqual(self.model.names, ["QuestionsOutput", "LegalOutput", "RisksOutput"])
        self.assertEqual([step.agent for step in state.steps], ["claims", "policy", "legal", "risk"])

    def test_a_failed_agent_still_leads_to_the_expert(self):
        state = self.workflow(FakeModel({**replies(), "LegalOutput": TimeoutError()})).run("a1", AnalysisState(CLAIM))
        self.assertEqual((state.recommendation.outcome, state.recommendation.reasons), (None, ("legal_agent_failed",)))
        with self.assertRaises(InvalidReview):
            self.workflow().resume("a1", review("approve"))

    def test_without_facts_only_the_risk_agent_follows(self):
        state = self.workflow(FakeModel({**replies(), "ClaimsOutput": TimeoutError()})).run("a1", AnalysisState(CLAIM))
        self.assertEqual([(step.agent, step.status) for step in state.steps], [("claims", "failed"), ("risk", "completed")])

    def test_analyses_do_not_mix_and_can_be_forgotten(self):
        workflow = self.workflow()
        workflow.run("a1", AnalysisState(CLAIM))
        workflow.run("a2", AnalysisState(CLAIM))
        workflow.forget("a1")
        with self.assertRaises(WorkflowInterrupted):
            workflow.resume("a1", review("approve"))
        self.assertEqual(workflow.resume("a2", review("approve")).decision.outcome, "approve")

    def test_the_graph_of_the_retriever_stays_out_of_the_checkpoints(self):
        class Search(TypedDict):
            secret: object

        graph = StateGraph(Search)
        graph.add_node("find", lambda state: {"secret": lambda: None})  # cannot be saved
        graph.add_edge(START, "find")
        graph.add_edge("find", END)
        retriever = graph.compile()

        def find_passages(question, limit):
            retriever.invoke({"secret": None})
            return {"hits": [HIT]}

        state = self.workflow(search=find_passages).run("a1", AnalysisState(CLAIM))
        self.assertEqual(state.failed, ())
        with self.open_checkpoints() as saver:
            namespaces = {item.config["configurable"]["checkpoint_ns"] for item in saver.list({"configurable": {"thread_id": "a1"}})}
        self.assertEqual(namespaces, {""})


class MemoryWorkflowTests(WorkflowBehaviour, unittest.TestCase):
    def setUp(self):
        saver = InMemorySaver()
        self.open_checkpoints = lambda: nullcontext(saver)


@integration("DATABASE_TEST_URL")
class PostgresWorkflowTests(WorkflowBehaviour, DatabaseCase):
    def setUp(self):
        super().setUp()
        self.open_checkpoints = checkpoints.open_checkpoints


if __name__ == "__main__":
    unittest.main()
