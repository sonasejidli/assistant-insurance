"""What happened to a claim. Other processes react to these events, so their names and fields are a contract."""

from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import ClassVar, Literal
from uuid import uuid4

from App.modules.agents.domain.decision import Action


Stage = Literal["analysis", "finalization"]


def _new_id() -> str:
    return uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, kw_only=True)
class Event:
    """An event never changes. New or changed fields need a new version. Events hold ids and codes, never text of a claim."""

    name: ClassVar[str]
    version: ClassVar[int] = 1
    aggregate_id: str  # the analysis
    correlation_id: str  # the same in every event and log line that follows from one submitted claim
    event_id: str = field(default_factory=_new_id)
    occurred_at: datetime = field(default_factory=_now)


@dataclass(frozen=True, kw_only=True)
class ClaimSubmitted(Event):
    """A claim was saved. The agents have to analyze it."""

    name = "claim.submitted"


@dataclass(frozen=True, kw_only=True)
class HumanReviewRequired(Event):
    """The agents are done. An expert has to decide."""

    name = "review.required"


@dataclass(frozen=True, kw_only=True)
class ReviewRecorded(Event):
    """The expert decided. The paused workflow has to finish."""

    name = "review.recorded"
    action: Action


@dataclass(frozen=True, kw_only=True)
class DecisionFinalized(Event):
    """The decision of the expert took effect."""

    name = "decision.finalized"
    status: Literal["completed", "rejected"]


@dataclass(frozen=True, kw_only=True)
class AnalysisFailed(Event):
    """Every attempt of a stage failed. reason is the type of the last error."""

    name = "analysis.failed"
    stage: Stage
    reason: str


EVENTS: dict[str, type[Event]] = {
    kind.name: kind for kind in (ClaimSubmitted, HumanReviewRequired, ReviewRecorded, DecisionFinalized, AnalysisFailed)}


@dataclass(frozen=True)
class Envelope:
    """An event as it is stored and sent. Every kind has the same fields, and payload holds what is special to it."""

    event_id: str
    type: str
    version: int
    aggregate_id: str
    correlation_id: str
    occurred_at: datetime
    payload: dict[str, str] = field(default_factory=dict)


def envelope(event: Event) -> Envelope:
    common = {item.name for item in fields(Event)}
    payload = {item.name: str(getattr(event, item.name)) for item in fields(event) if item.name not in common}
    return Envelope(event.event_id, event.name, event.version, event.aggregate_id, event.correlation_id, event.occurred_at, payload)


def known(event: Envelope) -> bool:
    """Tell whether this code understands the event. Another version may mean something else."""
    kind = EVENTS.get(event.type)
    return kind is not None and kind.version == event.version


@dataclass(frozen=True)
class Delivery:
    """One attempt to handle an event."""

    event: Envelope
    attempt: int = 1
    last: bool = False  # no further attempt follows a failure
    replayed: bool = False  # an operator sent the event again after every attempt had failed
