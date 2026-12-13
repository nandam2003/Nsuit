from decimal import Decimal

from django.core.exceptions import ValidationError
from nsuite_core.utils.money import round4


def product_unit_choices(product, *, include_blank=False):
    choices = [
        ("BOX", product.outer_pack_label),
        ("STRIP", product.middle_pack_label),
        ("UNIT", product.base_unit_label),
    ]
    return [("", "---------"), *choices] if include_blank else choices


def product_unit_label(product, unit, fallback=""):
    labels = dict(product_unit_choices(product))
    return labels.get(unit, fallback)


def base_unit_sale_rate(product, unit, rate):
    if unit not in {"BOX", "STRIP", "UNIT"}:
        raise ValidationError("Invalid sale rate unit.")
    if not isinstance(rate, Decimal) or not rate.is_finite() or rate < 0:
        raise ValidationError("Sale rate must be a non-negative decimal amount.")
    units = product.to_base_units(1, unit)
    if units <= 0:
        raise ValidationError("Product unit conversion is invalid.")
    result = round4(rate / units)
    if rate > 0 and result == 0:
        raise ValidationError("Sale rate is too small to represent per base unit.")
    return result
