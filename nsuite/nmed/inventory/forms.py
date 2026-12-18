from decimal import Decimal
from uuid import uuid4

from django import forms

from nmed.catalog.models import Product
from nmed.catalog.widgets import ProductSelect


class OpeningStockForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.unscoped_objects.none(), widget=ProductSelect)
    batch_number = forms.CharField(max_length=50)
    expiry = forms.DateField(
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Select the full expiry date.",
    )
    mrp = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"))
    purchase_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"), help_text="Tax-exclusive rate per unit"
    )
    sale_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"), help_text="Tax-exclusive rate per unit"
    )
    quantity = forms.IntegerField(min_value=1, help_text="Opening quantity")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True, is_composite=False)
            .select_related("manufacturer")
            .prefetch_related("components__component")
            .order_by("name")
        )


class OpeningStockEntryForm(OpeningStockForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)


class BatchSaleRateForm(forms.Form):
    sale_rate = forms.DecimalField(
        max_digits=10,
        decimal_places=4,
        min_value=Decimal("0"),
        help_text="Tax-exclusive sale rate per unit.",
    )

