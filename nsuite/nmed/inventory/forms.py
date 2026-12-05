from decimal import Decimal
from uuid import uuid4

from django import forms
from nsuite_core.utils.dates import parse_expiry_str

from nmed.catalog.models import Product
from nmed.catalog.widgets import ProductUnitSelect


class OpeningStockForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.unscoped_objects.none(), widget=ProductUnitSelect)
    batch_number = forms.CharField(max_length=50)
    expiry = forms.CharField(max_length=7, help_text="Expiry printed on the pack, MM/YY or MM/YYYY")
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

    def clean_expiry(self):
        value = self.cleaned_data["expiry"]
        parts = value.split("/")
        if len(parts) != 2 or len(parts[0]) != 2 or len(parts[1]) not in (2, 4):
            raise forms.ValidationError("Use MM/YY or MM/YYYY.")
        if not all(part.isascii() and part.isdigit() for part in parts):
            raise forms.ValidationError("Use MM/YY or MM/YYYY.")
        if len(parts[1]) == 4 and int(parts[1]) < 1000:
            raise forms.ValidationError("Enter a valid four-digit year.")
        try:
            return parse_expiry_str(value)
        except ValueError as exc:
            raise forms.ValidationError("Enter a valid expiry month and year.") from exc


class OpeningStockEntryForm(OpeningStockForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
