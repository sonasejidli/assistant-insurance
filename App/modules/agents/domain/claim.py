"""What a claimant submits, and the facts found in it."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal


Language = Literal["az", "en", "ru"]


@dataclass(frozen=True)
class Document:
    name: str
    text: str


@dataclass(frozen=True)
class Submission:
    description: str
    documents: tuple[Document, ...] = ()
    policy_text: str | None = None
    policy_number: str | None = None
    claim_reference: str | None = None
    language: Language = "az"


@dataclass(frozen=True)
class ClaimFacts:
    summary: str
    event_type: str | None = None
    event_date: date | None = None
    notification_date: date | None = None
    claimed_amount: Decimal | None = None
    currency: str | None = None
    documents: tuple[str, ...] = ()
    missing_documents: tuple[str, ...] = ()  # named in the text but not attached
    missing_information: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()  # fields whose value the text does not contain
    retrieved_documents: tuple[Document, ...] = ()  # fetched from the insurer's system


def missing_information(known: dict) -> tuple[str, ...]:
    """Name what a claim needs before anyone can decide on it."""
    return tuple(name for name in ("event_type", "event_date", "claimed_amount", "documents") if not known.get(name))
