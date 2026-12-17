"""What each agent and each external tool has to return. Replies that do not fit are refused."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from App.modules.agents.domain.claim import Document
from App.modules.agents.domain.coverage import CoverageStatus, InsuranceType
from App.modules.agents.domain.risk import RelatedClaim, Severity


Quote = Annotated[str, Field(max_length=1000, description="Copied word for word from the text")]
Currency = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Za-z]{3}$")]
Amount = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]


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
    policy_number: str
    text: str = Field(min_length=1)


class ClaimDocuments(BaseModel):
    documents: list[Document]


class RelatedClaims(BaseModel):
    claims: list[RelatedClaim]
