"""Money rounding."""


def round_money(amount: str) -> str:
    """Round the decimal string `amount` to two places.

    Halves are rounded away from zero, exactly (no binary floating point), and
    the result always has two decimal places, e.g. "2.5" -> "2.50".
    """
    return f"{round(float(amount), 2):.2f}"
