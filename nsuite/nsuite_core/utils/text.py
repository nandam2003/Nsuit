"""
nsuite_core.utils.text – Text utilities for Indian business documents.

amount_in_words()  → converts Decimal to Indian number words (Rupees/Paise).
"""
from decimal import Decimal

from num2words import num2words


def amount_in_words(amount: Decimal) -> str:
    """
    Convert an amount to Indian English words.

    Example:
        amount_in_words(Decimal("12345.50"))
        → "Rupees Twelve Thousand Three Hundred Forty Five and Fifty Paise Only"
    """
    amount = Decimal(str(amount))
    rupees = int(amount)
    paise = round((amount - rupees) * 100)

    rupees_words = num2words(rupees, lang="en_IN").title()
    result = f"Rupees {rupees_words}"

    if paise > 0:
        paise_words = num2words(paise, lang="en_IN").title()
        result += f" And {paise_words} Paise"

    result += " Only"
    return result


def indian_number_format(value) -> str:
    """
    Format a number in Indian numbering system (Lakhs/Crores).
    E.g.: 1234567 → '12,34,567'
    """
    s = str(int(value))
    if len(s) <= 3:
        return s
    # Last 3 digits, then groups of 2
    result = s[-3:]
    s = s[:-3]
    while s:
        result = s[-2:] + "," + result
        s = s[:-2]
    return result
