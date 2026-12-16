"""Request bodies of the account routes."""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from App.modules.users.application.accounts import normalize_email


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
