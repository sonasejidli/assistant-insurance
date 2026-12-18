"""The state the agents share, and the order in which the supervisor calls them."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from App.modules.agents.domain.claim import ClaimFacts, Submission
from App.modules.agents.domain.coverage import Coverage
from App.modules.agents.domain.decision import FinalDecision, Recommendation, Review
from App.modules.agents.domain.legal import LegalEvidence
from App.modules.agents.domain.risk import RiskAssessment


AgentName = Literal["claims", "policy", "legal", "risk"]
AGENTS: tuple[AgentName, ...] = ("claims", "policy", "legal", "risk")
Status = Literal["running", "awaiting_review", "finalizing", "completed", "rejected", "failed"]
JobStatus = Literal["pending", "running", "succeeded", "failed"]


@dataclass(frozen=True)
class Step:
    """How one agent did. It holds counts, never text."""

    agent: AgentName
    status: Literal["completed", "failed"]
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    model_calls: int = 0
    input_chars: int = 0
    output: dict[str, int] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class AnalysisState:
    submission: Submission
    facts: ClaimFacts | None = None
    coverage: Coverage | None = None
    legal: LegalEvidence | None = None
    risks: RiskAssessment | None = None
    recommendation: Recommendation | None = None
    review: Review | None = None
    decision: FinalDecision | None = None
    steps: tuple[Step, ...] = ()

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(step.agent for step in self.steps if step.status == "failed")


@dataclass(frozen=True)
class Job:
    """The background work on an analysis: first the agents, and after the decision the step that makes it final."""

    status: JobStatus = "pending"
    attempts: int = 0


@dataclass(frozen=True)
class Analysis:
    """One submitted claim and how far it has come."""

    id: str
    submitted_by: str
    status: Status
    state: AnalysisState
    created_at: datetime
    updated_at: datetime
    error: str | None = None
    job: Job = Job()


def next_agent(steps: tuple[Step, ...]) -> AgentName | None:
    """Without facts, the contract and the law cannot be applied, so only the risk rules still run."""
    done = {step.agent for step in steps}
    without_facts = any(step.agent == "claims" and step.status == "failed" for step in steps)
    order: tuple[AgentName, ...] = ("claims", "risk") if without_facts else AGENTS
    return next((name for name in order if name not in done), None)
