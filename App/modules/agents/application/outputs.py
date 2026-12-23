"""What each agent and each external tool has to return. Replies that do not fit are refused."""

from datetime import date
from decimal import Decimal
import re
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, StrictBool, StringConstraints, model_validator

from App.modules.agents.domain.claim import Document
from App.modules.agents.domain.coverage import CoverageStatus, InsuranceType
from App.modules.agents.domain.risk import RelatedClaim, Severity


Quote = Annotated[str, Field(max_length=1000, description="Copied word for word from the text")]
Currency = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")]
Amount = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]


class BrokenRule(ValueError):
    """A reply breaks a rule of this application. The rule is named by a code, which is written to the log."""


def written_date(value):
    """A day written as 2026-12-31 and nothing else. A number would be read as seconds since 1970."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise BrokenRule("date_not_iso")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise BrokenRule("date_not_a_day") from None
    return value


def written_amount(value):
    """An amount as a JSON number, or written as 40000 or 40000.50 and nothing else. "40.000" would be read as forty."""
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,13}(\.[0-9]{1,2})?", value):
        raise BrokenRule("amount_not_plain")
    return value


def absent_is_found(value):
    """null stands for a field that is left out, as it does for the terms."""
    return True if value is None else value


RecordedDate = Annotated[date, BeforeValidator(written_date)]


class TextFact(BaseModel):
    value: str = Field(min_length=1, max_length=200)
    quote: Quote


class DateFact(BaseModel):
    value: date
    quote: Quote


class MoneyFact(BaseModel):
    value: Amount
    currency: Currency = Field(description="ISO 4217 code, for example AZN")
    quote: Quote


class ClaimsOutput(BaseModel):
    summary: str = Field(max_length=1500)
    event_type: TextFact | None = None
    event_date: DateFact | None = None
    notification_date: DateFact | None = None
    claimed_amount: MoneyFact | None = None
    documents_mentioned_but_not_attached: list[str] = Field(default_factory=list, max_length=20)


class ExclusionOutput(BaseModel):
    quote: Quote
    explanation: str = Field(max_length=600)
    applies: bool


class InsuranceFact(BaseModel):
    value: InsuranceType = Field(description="voluntary: every voluntary contract, such as motor hull (kasko), property or travel, except "
                                             "medical ones. compulsory: insurance the law requires, such as motor liability. "
                                             "occupational: accidents at work. medical: health insurance")
    quote: Quote


class PolicyOutput(BaseModel):
    opinion: CoverageStatus
    insurance: InsuranceFact | None = Field(default=None, description="The type of insurance and the words of the contract that show it")
    clause: Quote | None = None
    start: DateFact | None = None
    end: DateFact | None = None
    limit: MoneyFact | None = None
    deductible: MoneyFact | None = None
    exclusions: list[ExclusionOutput] = Field(default_factory=list, max_length=20)


class QuestionsOutput(BaseModel):
    questions: list[Annotated[str, Field(min_length=3, max_length=300)]] = Field(min_length=1, max_length=3)


class FindingOutput(BaseModel):
    statement: str = Field(min_length=3, max_length=800)
    quote: Quote
    passage_ids: list[str] = Field(min_length=1, max_length=5)


class LegalOutput(BaseModel):
    findings: list[FindingOutput] = Field(default_factory=list, max_length=10)


class RiskOutput(BaseModel):
    kind: Literal["inconsistent_statements", "inconsistent_amounts", "inconsistent_dates", "altered_document", "other"]
    severity: Severity
    explanation: str = Field(max_length=600)
    quotes: list[Quote] = Field(min_length=1, max_length=4)


class RisksOutput(BaseModel):
    risks: list[RiskOutput] = Field(default_factory=list, max_length=10)


# Results of the external tools

class PolicyRecord(BaseModel):
    """What the insurer has on record for a contract number.

    found is false when the insurer has no contract with this number, which is an answer and not a failure of the
    tool. The terms are optional. Where the insurer states them, they count before what a model reads in the text.
    A reply that contradicts itself or states a term in another form is refused as a whole.
    """

    policy_number: str
    found: Annotated[StrictBool, BeforeValidator(absent_is_found)] = True
    text: str | None = Field(default=None, min_length=1)
    start: RecordedDate | None = None
    end: RecordedDate | None = None
    # The bounds stand before the function, as in Amount: after it, older pydantic versions drop the bound on whole digits.
    property_limit: Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=2), BeforeValidator(written_amount)] | None = None
    deductible: Annotated[Amount, BeforeValidator(written_amount)] | None = None
    currency: Currency | None = None

    @model_validator(mode="before")
    @classmethod
    def nothing_beside_not_found(cls, data):
        """A server may report a failure of its own in fields that this application does not know. Such a reply is
        not the answer that the insurer has no contract with this number."""
        if isinstance(data, dict) and data.get("found") is False and any(
                value is not None for name, value in data.items() if name not in cls.model_fields):
            raise BrokenRule("not_found_with_other_fields")
        return data

    @model_validator(mode="after")
    def check(self):
        terms = (self.start, self.end, self.property_limit, self.deductible, self.currency)
        if self.found and self.text is None:
            raise BrokenRule("found_without_text")
        if not self.found and (self.text is not None or any(term is not None for term in terms)):
            raise BrokenRule("not_found_with_text_or_terms")
        if (self.property_limit is not None or self.deductible is not None) and self.currency is None:
            raise BrokenRule("amount_without_currency")
        if self.start and self.end and self.end < self.start:
            raise BrokenRule("end_before_start")
        return self


class ClaimDocuments(BaseModel):
    documents: list[Document]


class RelatedClaims(BaseModel):
    claims: list[RelatedClaim]
