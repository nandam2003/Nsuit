"""
nsuite_core.utils.dates – Date utility functions for pharma billing.
"""
import calendar
from datetime import date


def expiry_last_day(month: int, year: int) -> date:
    """
    Convert pharma MM/YY expiry to the last day of that month.

    E.g.:  expiry_last_day(8, 2027) → date(2027, 8, 31)
           expiry_last_day(2, 2028) → date(2028, 2, 29)  (leap year)

    The last valid sale date equals this date.
    Stock is blocked from (expiry_date + 1 day) onwards.
    """
    if year < 100:
        # Two-digit year: treat as 2000+
        year = 2000 + year
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day)


def parse_expiry_str(expiry_str: str) -> date:
    """
    Parse 'MM/YY' or 'MM/YYYY' string to last-day-of-month date.

    Raises ValueError for invalid format.
    """
    expiry_str = expiry_str.strip()
    parts = expiry_str.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid expiry format: '{expiry_str}'. Expected MM/YY.")
    try:
        month = int(parts[0])
        year = int(parts[1])
    except ValueError as exc:
        raise ValueError(f"Invalid expiry format: '{expiry_str}'.") from exc
    if not (1 <= month <= 12):
        raise ValueError(f"Invalid month {month} in expiry '{expiry_str}'.")
    return expiry_last_day(month, year)


def format_expiry(d: date) -> str:
    """Keep the day visible when the expiry is not at the end of the month."""
    if d == expiry_last_day(d.month, d.year):
        return d.strftime("%m/%y")
    return d.strftime("%d/%m/%Y")


def financial_year_for(d: date) -> str:
    """
    Return the Indian financial year string for a given date.

    April–March cycle (e.g., 2026-04-01 to 2027-03-31 → "2026-27").
    """
    if d.month >= 4:
        return f"{d.year}-{str(d.year + 1)[2:]}"
    return f"{d.year - 1}-{str(d.year)[2:]}"


def fy_start(fy: str) -> date:
    """Return the start date (April 1) of a financial year string like '2026-27'."""
    year = int(fy.split("-")[0])
    return date(year, 4, 1)


def fy_end(fy: str) -> date:
    """Return the end date (March 31) of a financial year string like '2026-27'."""
    year = int(fy.split("-")[0]) + 1
    return date(year, 3, 31)
