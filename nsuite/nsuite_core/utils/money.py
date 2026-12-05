"""
nsuite_core.utils.money – Decimal money helpers.

All financial arithmetic uses Python's decimal.Decimal with ROUND_HALF_UP.
Never use float for money.
"""
from decimal import ROUND_HALF_UP, Decimal


def d(value) -> Decimal:
    """Convert any numeric value to Decimal safely."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def round2(value) -> Decimal:
    """Round to 2 decimal places (ROUND_HALF_UP)."""
    return d(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def round4(value) -> Decimal:
    """Round to 4 decimal places — for unit rates."""
    return d(value).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def round0(value) -> Decimal:
    """Round to nearest rupee (ROUND_HALF_UP) — for net invoice amount."""
    return d(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def pct(value, percentage) -> Decimal:
    """Calculate percentage of a value, rounded to 2dp."""
    return round2(d(value) * d(percentage) / Decimal("100"))


ZERO = Decimal("0.00")
