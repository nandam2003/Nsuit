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
