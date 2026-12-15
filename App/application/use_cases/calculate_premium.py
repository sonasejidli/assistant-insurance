"""Multiply a premium base by a rate the user entered."""

from decimal import Decimal

from App.domain.answers.premium import premium_amount
from App.domain.answers.templates import get_disclaimer_footer


def calculate_premium(base_azn: Decimal, rate_percent: Decimal, language: str) -> dict:
    return {"amount_azn": str(premium_amount(base_azn, rate_percent)), "base_azn": str(base_azn),
            "rate_percent": str(rate_percent), "disclaimer": get_disclaimer_footer(language),
            "warning": "Arithmetic only: the entered rate and base are not verified against any law, threshold, or eligibility condition."}
