"""LangGraph implementation of the workflow port.

supervisor -> claims -> policy -> legal -> risk -> recommend -> human_review (pause) -> final_decision
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import partial
from operator import add
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from App.modules.agents.application.agents.team import RESULTS, AgentTeam
from App.modules.agents.application.serialization import dump, load
from App.modules.agents.domain.decision import Review, finalize, recommend
from App.modules.agents.domain.state import AgentName, AnalysisState, next_agent


class GraphState(TypedDict, total=False):
    """The shared state as plain JSON values, so a checkpoint never depends on Python classes."""

    analysis_id: str
    submission: dict[str, Any]
    facts: dict[str, Any] | None
    coverage: dict[str, Any] | None
    legal: dict[str, Any] | None
    risks: dict[str, Any] | None
    recommendation: dict[str, Any] | None
    review: dict[str, Any] | None
    decision: dict[str, Any] | None
    steps: Annotated[list[dict[str, Any]], add]


class WorkflowInterrupted(RuntimeError):
    """The graph stopped somewhere else than at the review."""


def restore(values: GraphState | dict[str, Any]) -> AnalysisState:
    return load(AnalysisState, {name: value for name, value in values.items() if name != "analysis_id"})


class LangGraphWorkflow:
    def __init__(self, team: AgentTeam, open_checkpoints: Callable[[], AbstractContextManager[BaseCheckpointSaver]],
                 callbacks: Callable[[], list[Any]] = list):
        self.team = team
        self.open_checkpoints = open_checkpoints
        # What watches a run, such as the tracing of model calls. It never takes part in the work.
        self.callbacks = callbacks

    def _thread(self, analysis_id: str, tolerant: bool = True) -> RunnableConfig:
        config = thread(analysis_id, tolerant)
        if watchers := self.callbacks():
            # The session groups the analysis and the later finishing of the decision, which are two runs.
            config.update(callbacks=watchers, run_name="claim_analysis",
                          metadata={"analysis_id": analysis_id, "langfuse_session_id": analysis_id,
                                    "langfuse_tags": ["claim-analysis"]})
        return config

    def run(self, analysis_id: str, state: AnalysisState, *, tolerant: bool = True) -> AnalysisState:
        with self.open_checkpoints() as checkpoints:
            graph, config = self._build(checkpoints), self._thread(analysis_id, tolerant)
            self._reach_review(graph, config, {"analysis_id": analysis_id, "submission": dump(state.submission)})
            return restore(graph.get_state(config).values)

    def resume(self, analysis_id: str, review: Review) -> AnalysisState:
        with self.open_checkpoints() as checkpoints:
            graph, config = self._build(checkpoints), self._thread(analysis_id)
            snapshot = graph.get_state(config)
            if not snapshot.values:
                raise WorkflowInterrupted()
            if snapshot.values.get("review") is None:
                self._reach_review(graph, config, None)
                graph.invoke(Command(resume=dump(review)), config, durability="sync")
            elif snapshot.next:  # a restart came between the review and the decision
                graph.invoke(None, config, durability="sync")
            return restore(graph.get_state(config).values)

    def forget(self, analysis_id: str) -> None:
        with self.open_checkpoints() as checkpoints:
            checkpoints.delete_thread(analysis_id)

    @staticmethod
    def _reach_review(graph: CompiledStateGraph, config: RunnableConfig, start: dict[str, Any] | None) -> None:
        """Run until the expert has to decide. Finished steps of an earlier attempt are not repeated."""
        snapshot = graph.get_state(config)
        if not snapshot.interrupts:
            graph.invoke(None if snapshot.values else start, config, durability="sync")
            if not graph.get_state(config).interrupts:
                raise WorkflowInterrupted()

    def _build(self, checkpoints: BaseCheckpointSaver) -> CompiledStateGraph:
        graph = StateGraph(GraphState)
        graph.add_node("supervisor", supervise, destinations=(*(f"{name}_agent" for name in RESULTS), "recommend"))
        for name in RESULTS:
            graph.add_node(f"{name}_agent", partial(self._run_agent, name))
            graph.add_edge(f"{name}_agent", "supervisor")
        graph.add_node("recommend", make_recommendation)
        graph.add_node("human_review", human_review, destinations=("final_decision", END))
        graph.add_node("final_decision", final_decision)
        graph.add_edge(START, "supervisor")
        graph.add_edge("recommend", "human_review")
        graph.add_edge("final_decision", END)
        return graph.compile(checkpointer=checkpoints)

    def _run_agent(self, name: AgentName, state: GraphState, config: RunnableConfig) -> dict[str, Any]:
        """An agent that raises leaves no checkpoint, so the next run starts again at this agent and not before it."""
        tolerant = config.get("configurable", {}).get("tolerant", True)
        finding, step = self.team.run(name, state.get("analysis_id", ""), restore(state), tolerant=tolerant)
        return {RESULTS[name]: dump(finding), "steps": [dump(step)]}


def thread(analysis_id: str, tolerant: bool = True) -> RunnableConfig:
    return {"configurable": {"thread_id": analysis_id, "tolerant": tolerant}}


def supervise(state: GraphState) -> Command[str]:
    name = next_agent(restore(state).steps)
    return Command(goto=f"{name}_agent" if name else "recommend")


def make_recommendation(state: GraphState) -> dict[str, Any]:
    known = restore(state)
    return {"recommendation": dump(recommend(known.facts, known.coverage, known.legal, known.risks, known.failed))}


def human_review(state: GraphState) -> Command[str]:
    """Pause until the expert decides. LangGraph runs this function again from the top when the decision arrives."""
    review = load(Review, interrupt({"recommendation": state.get("recommendation")}))
    return Command(update={"review": dump(review)}, goto=END if review.action == "reject" else "final_decision")


def final_decision(state: GraphState) -> dict[str, Any]:
    known = restore(state)
    if known.recommendation is None or known.review is None:
        raise WorkflowInterrupted()
    return {"decision": dump(finalize(known.recommendation, known.review))}
