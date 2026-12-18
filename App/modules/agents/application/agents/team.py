"""Run one agent, measure it and keep its failure from stopping the analysis."""

from collections.abc import Callable
from dataclasses import fields
from time import perf_counter
from typing import Any

from App.modules.agents.application.agents.claims import ClaimsAgent
from App.modules.agents.application.agents.legal import LegalAgent
from App.modules.agents.application.agents.policy import PolicyAgent
from App.modules.agents.application.agents.risk import RiskAgent
from App.modules.agents.application.agents.session import Session
from App.modules.agents.application.ports import AgentModel, LegalSearch, StepLog, ToolGateway
from App.modules.agents.domain.state import AgentName, AnalysisState, Step


# The field of the state that each agent fills.
RESULTS: dict[AgentName, str] = {"claims": "facts", "policy": "coverage", "legal": "legal", "risk": "risks"}


class AgentTeam:
    def __init__(self, model: AgentModel, search: LegalSearch, tools: ToolGateway, log: StepLog,
                 early_claim_days: Callable[[], int]):
        self.model = model
        self.log = log
        self.agents: dict[AgentName, Callable[[AnalysisState, Session], Any]] = {
            "claims": ClaimsAgent(tools), "policy": PolicyAgent(tools), "legal": LegalAgent(search),
            "risk": RiskAgent(tools, early_claim_days)}

    def run(self, name: AgentName, analysis_id: str, state: AnalysisState, *, tolerant: bool = True) -> tuple[Any, Step]:
        """Return the finding, or None if the agent failed, and how the run went.

        Unless tolerant, Unavailable passes through: the service may answer later, so nothing is recorded yet.
        """
        session, start, finding = Session(self.model, tolerant=tolerant), perf_counter(), None
        try:
            finding = self.agents[name](state, session)
        except Exception as exc:
            session.note(exc)
        step = Step(
            agent=name, status="failed" if finding is None else "completed",
            latency_ms=round((perf_counter() - start) * 1000, 2), input_tokens=session.input_tokens,
            output_tokens=session.output_tokens, model_calls=session.calls, input_chars=session.input_chars,
            output={} if finding is None else counts(finding), error=", ".join(session.errors) or None,
        )
        self.log(analysis_id, step)
        return finding, step


def counts(finding) -> dict[str, int]:
    return {field.name: len(value) for field in fields(finding) if isinstance(value := getattr(finding, field.name), tuple)}
