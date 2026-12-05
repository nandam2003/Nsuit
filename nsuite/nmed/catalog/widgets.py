from django import forms


class ProductUnitSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        product = getattr(value, "instance", None)
        if product is not None:
            option["label"] = f"{label} [Base unit: {product.base_unit_label}]"
            option["attrs"].update({
                "data-base-unit": product.base_unit_label,
                "data-middle-unit": product.middle_pack_label,
                "data-outer-unit": product.outer_pack_label,
            })
        return option
