"""Request bodies of the HTTP API."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from App.application.use_cases.accounts import normalize_email
from App.application.use_cases.ask_question import AskCommand
from App.application.use_cases.search_documents import SearchCommand


Topic = Literal["tariff", "exclusion", "deadline"]


def given(model: BaseModel | None) -> dict:
    return model.model_dump(exclude_none=True, mode="json") if model else {}


class SearchFilters(BaseModel):
    as_of: date | None = None
    insurance_type: str | None = Field(default=None, max_length=100)
    law: str | None = Field(default=None, max_length=300)
    topic: Topic | None = None

    @field_validator("insurance_type", "law")
    @classmethod
    def clean_filter(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class CaseDates(BaseModel):
    insured_event_date: date | None = None
    claim_notification_date: date | None = None
    claim_date: date | None = None
    contract_start: date | None = None
    contract_termination: date | None = None
    requested_reference_date: date | None = None


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    filters: SearchFilters | None = None
    article: str | None = Field(default=None, pattern=r"^\d+(?:-\d+)?(?:\.\d+(?:-\d+)?)*$")
    language: Literal["auto", "en", "az", "ru"] = "auto"
    mode: Literal["question", "exclusions", "tariff", "claims", "limits", "rights", "comparison", "scenario"] = "question"
    history: list[str] = Field(default_factory=list, max_length=5)
    compare_laws: list[str] = Field(default_factory=list, max_length=2)
    case_dates: CaseDates | None = None

    @field_validator("history", "compare_laws")
    @classmethod
    def clean_items(cls, values: list[str]) -> list[str]:
        if any(not value.strip() or len(value) > 500 for value in values):
            raise ValueError("Items must be nonempty and at most 500 characters")
        return [value.strip() for value in values]


def ask_command(question: Question) -> AskCommand:
    return AskCommand(question=question.question, filters=given(question.filters), article=question.article,
                      language=question.language, mode=question.mode, history=question.history,
                      compare_laws=question.compare_laws, case_dates=given(question.case_dates))


def search_request(default_limit: int) -> type[Question]:
    """The search body. Its documented default limit is a deployment setting."""

    class SearchRequest(Question):
        question: str = Field(min_length=3, max_length=500)
        limit: int = Field(default=default_limit, ge=1, le=50)

    return SearchRequest


def search_command(query) -> SearchCommand:
    return SearchCommand(question=query.question, limit=query.limit, filters=given(query.filters), article=query.article,
                         language=query.language, history=query.history)


class Calculation(BaseModel):
    base_azn: Decimal = Field(ge=0, le=Decimal("1000000000000"), allow_inf_nan=False)
    rate_percent: Decimal = Field(ge=0, le=100, allow_inf_nan=False)
    language: Literal["en", "az", "ru"] = "en"


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def clean_email(cls, value):
        return normalize_email(value)


class Registration(Credentials):
    password: str = Field(min_length=8, max_length=128)
