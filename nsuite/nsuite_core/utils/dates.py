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
    if isinstance(year, bool) or not isinstance(year, int) or year < 0 or (100 <= year < 1000):
        raise ValueError(f"Invalid expiry year: {year}.")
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
    month_part, year_part = parts[0].strip(), parts[1].strip()
    if not month_part.isdigit() or not year_part.isdigit() or len(year_part) not in (2, 4):
        raise ValueError(f"Invalid expiry format: '{expiry_str}'.")
    month = int(month_part)
    year = int(year_part)
    if len(year_part) == 4 and year < 1000:
        raise ValueError(f"Invalid expiry year in '{expiry_str}'.")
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


def validate_bill_date(
    bill_date: date,
    *,
    today: date,
    latest_date: date | None = None,
    label: str = "Bill date",
) -> None:
    """Validate that bill_date is not in the future, not in a closed FY, and monotonic if required."""
    if bill_date > today:
        raise ValueError(f"{label} cannot be in the future.")
    current_fy_start = fy_start(financial_year_for(today))
    if bill_date < current_fy_start:
        raise ValueError(
            f"{label} cannot be in a closed financial year (before {current_fy_start.isoformat()})."
        )
    if latest_date is not None and bill_date < latest_date:
        raise ValueError(
            f"{label} cannot be earlier than the latest finalised invoice date "
            f"({latest_date.isoformat()}) in this financial year."
        )
