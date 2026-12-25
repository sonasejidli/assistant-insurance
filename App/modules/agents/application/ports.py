"""Interfaces the use cases need. Infrastructure implements them."""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

from App.modules.agents.domain.decision import Review
from App.modules.agents.domain.events import Delivery, Envelope, Event
from App.modules.agents.domain.legal import Passage
from App.modules.agents.domain.state import AgentName, Analysis, AnalysisState, Job, Status, Step


class Unavailable(RuntimeError):
    """A service did not answer, or is left alone after repeated failures. A later attempt may succeed."""

    def __init__(self, service: str, retry_after: float = 0):
        super().__init__(service)
        self.service = service
        self.retry_after = retry_after  # seconds before another attempt makes sense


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
    """A configured tool did not return a usable result.

    problems names the tool and the kind of reply, and then says which fields of the reply broke which rule. It names
    fields and rules and never a value, so it may be written to the log.
    """

    def __init__(self, reason: str = "", problems: tuple[str, ...] = ()):
        super().__init__(reason)
        self.problems = problems


class ToolGateway(Protocol):
    """External systems. An agent reaches only the tools allowed for it."""

    def call(self, agent: AgentName, tool: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """Return the result, or None when no server offers this tool to the agent."""
        ...


class Workflow(Protocol):
    """Runs the agents and pauses for the expert. Its progress survives a restart."""

    def run(self, analysis_id: str, state: AnalysisState, *, tolerant: bool = True) -> AnalysisState:
        """Start or continue, and return when the expert has to decide. Finished agents do not run again.

        When tolerant, an agent that fails is recorded and the others go on. Otherwise an unavailable service
        stops the run with Unavailable, so that it can be repeated later.
        """
        ...

    def resume(self, analysis_id: str, review: Review) -> AnalysisState: ...

    def forget(self, analysis_id: str) -> None:
        """Delete the saved progress."""
        ...


@dataclass(frozen=True)
class Receipt:
    """Says that a consumer has handled an event. It is saved together with what the event changed."""

    consumer: str
    event_id: str


class AnalysisRepository(Protocol):
    """Each method is one transaction. Events passed to it are saved in that transaction, for the relay to publish."""

    def create(self, analysis: Analysis, events: Sequence[Event] = ()) -> None: ...

    def get(self, analysis_id: str) -> Analysis | None: ...

    def find(self, *, submitted_by: str | None, status: Status | None, limit: int) -> list[Analysis]: ...

    def update(self, analysis_id: str, status: Status, *, expected: Status, state: AnalysisState | None = None,
               error: str | None = None, job: Job | None = None, events: Sequence[Event] = (),
               receipt: Receipt | None = None) -> bool:
        """Change the status only if it is still the expected one and the receipt is new. Otherwise nothing is saved."""
        ...

    def record_review(self, analysis_id: str, review: Review, events: Sequence[Event] = ()) -> bool:
        """Save the audit entry and leave the review stage in one transaction. Return False if another review came first."""
        ...

    def track(self, analysis_id: str, job: Job) -> None:
        """Note how the background work is going. Nothing else changes."""
        ...

    def processed(self, receipt: Receipt) -> bool: ...

    def lock(self, analysis_id: str, *, wait: bool = False) -> AbstractContextManager[bool]:
        """Let one process at a time work on an analysis. The value tells whether the lock was acquired."""
        ...


class Rejected(RuntimeError):
    """An event cannot be handled, now or later. It goes to the dead letters."""


# Handles one delivery of an event. Returning means done. Rejected sends the event to the dead letters at once,
# and any other error leads to another attempt while the delivery is not the last one.
EventHandler = Callable[[Delivery], None]


class PublishFailed(RuntimeError):
    """The broker did not take an event."""


class EventPublisher(Protocol):
    def publish(self, event: Envelope, *, trace: str | None = None) -> None:
        """Return when the broker has stored the event. Raise PublishFailed otherwise.

        trace is what the outbox kept about the work that wrote the event. It is handed on as it is.
        """
        ...


@dataclass(frozen=True)
class Pending:
    event: Envelope
    attempts: int  # failed attempts to publish it
    trace: str | None = None  # where the work that wrote the event can be found in the traces, if that was recorded


class OutboxBatch(Protocol):
    @property
    def events(self) -> Sequence[Pending]: ...

    def published(self, event_id: str) -> None: ...

    def postponed(self, event_id: str, seconds: float, error: str) -> None: ...


class Outbox(Protocol):
    """The events that were saved with a change and wait to be published."""

    def batch(self, limit: int) -> AbstractContextManager[OutboxBatch]:
        """Reserve the oldest waiting events until the block ends. Other relays skip them meanwhile."""
        ...

    def waiting(self) -> tuple[int, float]:
        """How many events wait, and the age of the oldest in seconds."""
        ...

    def publish_unfinished(self) -> int:
        """Let the relay publish once more the events of analyses that still wait for a worker. Returns how many.

        For a database that was restored from a copy: it says "published" for events whose effect it no longer holds,
        and the queues may have delivered them long ago. An event has an effect once, so one that arrives twice does no harm.
        """
        ...


StepLog = Callable[[str, Step], None]
