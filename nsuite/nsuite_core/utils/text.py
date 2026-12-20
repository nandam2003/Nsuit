"""
nsuite_core.utils.text – Text utilities for Indian business documents.

amount_in_words()  → converts Decimal to Indian number words (Rupees/Paise).
"""
from decimal import Decimal

from num2words import num2words

from .money import round2


def amount_in_words(amount: Decimal) -> str:
    """
    Convert an amount to Indian English words.

    Example:
        amount_in_words(Decimal("12345.50"))
        → "Rupees Twelve Thousand Three Hundred Forty Five And Fifty Paise Only"
    """
    amount = round2(Decimal(str(amount)))
    if not amount.is_finite():
        raise ValueError("Amount must be finite.")
    is_negative = amount < 0
    abs_amount = abs(amount)
    rupees = int(abs_amount)
    paise = int((abs_amount - rupees) * 100)

    rupees_words = num2words(rupees, lang="en_IN").title()
    result = f"Rupees Minus {rupees_words}" if is_negative else f"Rupees {rupees_words}"

    if paise > 0:
        paise_words = num2words(paise, lang="en_IN").title()
        result += f" And {paise_words} Paise"

    result += " Only"
    return result


def indian_number_format(value) -> str:
    """
    Format a number in Indian numbering system (Lakhs/Crores).
    E.g.: 1234567 → '12,34,567', -12345.50 → '-12,345.50'
    """
    num = Decimal(str(value))
    if not num.is_finite():
        raise ValueError("Value must be finite.")
    sign = "-" if num < 0 else ""
    s = format(abs(num), "f")
    if "." in s:
        int_part, frac_part = s.split(".", 1)
        frac = f".{frac_part}"
    else:
        int_part, frac = s, ""
    if len(int_part) <= 3:
        return f"{sign}{int_part}{frac}"
    # Last 3 digits, then groups of 2
    result = int_part[-3:]
    int_part = int_part[:-3]
    while int_part:
        result = int_part[-2:] + "," + result
        int_part = int_part[:-2]
    return f"{sign}{result}{frac}"
