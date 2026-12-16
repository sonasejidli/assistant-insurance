"""Multiply a premium base by a rate the user entered."""

from collections.abc import Callable
from decimal import Decimal

from App.modules.premiums.domain.premium import premium_amount


def calculate_premium(base_azn: Decimal, rate_percent: Decimal, language: str, *, disclaimer: Callable[[str], str]) -> dict:
    return {"amount_azn": str(premium_amount(base_azn, rate_percent)), "base_azn": str(base_azn),
            "rate_percent": str(rate_percent), "disclaimer": disclaimer(language),
            "warning": "Arithmetic only: the entered rate and base are not verified against any law, threshold, or eligibility condition."}
