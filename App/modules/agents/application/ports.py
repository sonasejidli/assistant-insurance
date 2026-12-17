"""Interfaces the use cases need. Infrastructure implements them."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from App.modules.agents.domain.decision import Review
from App.modules.agents.domain.legal import Passage
from App.modules.agents.domain.state import AgentName, Analysis, AnalysisState, Status, Step


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class AgentModel(Protocol):
    def generate(self, system: str, content: str) -> ModelReply: ...


class LegalSearch(Protocol):
    def find(self, question: str, limit: int) -> list[Passage]: ...


class ToolFailed(RuntimeError):
    """A configured tool did not return a usable result."""


class ToolGateway(Protocol):
    """External systems. An agent reaches only the tools allowed for it."""

    def call(self, agent: AgentName, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Return the result, or None when no server offers this tool to the agent."""
        ...


class Workflow(Protocol):
    """Runs the agents and pauses for the expert. Its progress survives a restart."""

    def run(self, analysis_id: str, state: AnalysisState) -> AnalysisState:
        """Start or continue, and return when the expert has to decide."""
        ...

    def resume(self, analysis_id: str, review: Review) -> AnalysisState: ...

    def forget(self, analysis_id: str) -> None:
        """Delete the saved progress."""
        ...


class AnalysisRepository(Protocol):
    def create(self, analysis: Analysis) -> None: ...

    def get(self, analysis_id: str) -> Analysis | None: ...

    def find(self, *, submitted_by: str | None, status: Status | None, limit: int) -> list[Analysis]: ...

    def update(self, analysis_id: str, status: Status, *, expected: Status, state: AnalysisState | None = None,
               error: str | None = None) -> bool:
        """Change the status only if it is still the expected one."""
        ...

    def record_review(self, analysis_id: str, review: Review) -> bool:
        """Save the audit entry and leave the review stage in one transaction. Return False if another review came first."""
        ...

    def unfinished(self) -> list[tuple[str, Status]]: ...

    def lock(self, analysis_id: str, *, wait: bool = False) -> AbstractContextManager[bool]:
        """Let one process at a time work on an analysis. The value tells whether the lock was acquired."""
        ...


Background = Callable[[Callable[[], None]], None]
StepLog = Callable[[str, Step], None]
