import json

from django import forms


class ProductSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        product = getattr(value, "instance", None)
        if product is not None:
            unit = product.display_unit
            if product.is_composite:
                comps = [
                    {
                        "id": str(c.component_id),
                        "name": c.component.name,
                        "qty": c.quantity,
                        "unit": c.component.display_unit,
                    }
                    for c in product.components.all()
                ]
                summary = ", ".join(f"{c['qty']}×{c['name']}" for c in comps)
                option["label"] = f"{label} [Composite: {summary}]" if summary else f"{label} [Composite]"
            else:
                comps = []
                if product.unit_label:
                    option["label"] = f"{label} [{product.unit_label}]"
            option["attrs"].update({
                "data-unit-label": unit,
                "data-pack-display": product.pack_display or "",
                "data-short-code": product.short_code or "",
                "data-gst-rate": str(product.gst_rate),
                "data-is-composite": "true" if product.is_composite else "false",
                "data-components": json.dumps(comps),
            })
        return option

