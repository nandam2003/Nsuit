from decimal import Decimal
from uuid import uuid4

from django import forms

from nmed.catalog.models import Product
from nmed.catalog.units import product_unit_choices
from nmed.catalog.widgets import ProductUnitSelect


class OpeningStockForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.unscoped_objects.none(), widget=ProductUnitSelect)
    batch_number = forms.CharField(max_length=50)
    expiry = forms.DateField(
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Select the full expiry date.",
    )
    mrp = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    purchase_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"), help_text="Tax-exclusive rate per base unit"
    )
    sale_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"), help_text="Tax-exclusive rate per base unit"
    )
    quantity = forms.IntegerField(min_value=1, help_text="Opening quantity in base units")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(is_active=True).select_related(
            "manufacturer"
        ).order_by("name")

class OpeningStockEntryForm(OpeningStockForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)


class BatchSaleRateForm(forms.Form):
    unit = forms.ChoiceField()
    sale_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Tax-exclusive sale rate per selected unit; stored per base unit to four decimal places.",
    )

    def __init__(self, *args, product, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].choices = product_unit_choices(product)
