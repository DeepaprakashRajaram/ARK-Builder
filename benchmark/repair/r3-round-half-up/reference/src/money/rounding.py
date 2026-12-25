"""Money rounding."""

from decimal import ROUND_HALF_UP, Decimal


def round_money(amount: str) -> str:
    """Round the decimal string `amount` to two places.

    Halves are rounded away from zero, exactly (no binary floating point), and
    the result always has two decimal places, e.g. "2.5" -> "2.50".
    """
    return str(Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
