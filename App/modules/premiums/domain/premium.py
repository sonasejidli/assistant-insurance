"""Premium arithmetic."""

from decimal import Decimal, ROUND_HALF_UP


def premium_amount(base_azn: Decimal, rate_percent: Decimal) -> Decimal:
    return (base_azn * rate_percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
