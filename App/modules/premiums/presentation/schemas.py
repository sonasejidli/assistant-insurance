"""Request body of the calculator."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Calculation(BaseModel):
    base_azn: Decimal = Field(ge=0, le=Decimal("1000000000000"), allow_inf_nan=False)
    rate_percent: Decimal = Field(ge=0, le=100, allow_inf_nan=False)
    language: Literal["en", "az", "ru"] = "en"
