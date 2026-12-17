"""Request bodies of the claim analysis routes."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from App.modules.agents.application.use_cases.approve_decision import DecisionCommand
from App.modules.agents.domain.claim import Document, Language, Submission
from App.modules.agents.domain.decision import Action, Outcome


MAX_TOTAL_CHARS = 150_000
# PostgreSQL cannot store the null character.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00]*$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100_000, pattern=r"^[^\x00]*$")]


class DocumentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    text: Text


class ClaimBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: Text
    documents: list[DocumentBody] = Field(default_factory=list, max_length=20)
    policy_text: Text | None = None
    policy_number: Name | None = None
    claim_reference: Name | None = None
    language: Language = "az"

    @model_validator(mode="after")
    def check_size(self):
        texts = (self.description, self.policy_text or "", *(item.text for item in self.documents))
        if sum(map(len, texts)) > MAX_TOTAL_CHARS:
            raise ValueError(f"The texts may have at most {MAX_TOTAL_CHARS} characters together")
        return self


class DecisionBody(BaseModel):
    """approve accepts the recommendation, edit replaces it, and reject closes the case without a decision."""

    model_config = ConfigDict(extra="forbid")
    action: Action
    comment: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")
    outcome: Outcome | None = None
    amount: Decimal | None = Field(default=None, gt=0, max_digits=15, decimal_places=2)
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None

    @model_validator(mode="after")
    def check_edit(self):
        edits = (self.outcome, self.amount, self.currency)
        if self.action != "edit" and any(value is not None for value in edits):
            raise ValueError("Only an edit may set outcome, amount and currency")
        if self.outcome != "approve" and (self.amount is not None or self.currency is not None):
            raise ValueError("Only an approved claim has an amount")
        return self


StatusFilter = Literal["running", "awaiting_review", "finalizing", "completed", "rejected", "failed"]


def submission(body: ClaimBody) -> Submission:
    return Submission(body.description, tuple(Document(item.name, item.text) for item in body.documents), body.policy_text,
                      body.policy_number, body.claim_reference, body.language)


def decision_command(analysis_id: str, body: DecisionBody) -> DecisionCommand:
    return DecisionCommand(analysis_id, body.action, body.comment, body.outcome, body.amount, body.currency)
