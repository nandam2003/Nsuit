from decimal import Decimal
from uuid import uuid4

from django import forms
from django.forms import formset_factory
from django.utils import timezone

from nmed.billing.forms import SalesReturnForm
from nmed.catalog.units import product_unit_choices
from nmed.inventory.forms import OpeningStockForm
from nmed.parties.models import Party

from .models import PurchaseInvoice, PurchaseItem, PurchaseReturn


class PurchaseEntryForm(forms.Form):
    supplier = forms.ModelChoiceField(queryset=Party.unscoped_objects.none())
    bill_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    supplier_invoice_no = forms.CharField(max_length=50)
    supplier_invoice_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    invoice_type = forms.ChoiceField(choices=PurchaseInvoice.InvoiceType.choices)
    payment_mode = forms.ChoiceField(choices=PurchaseInvoice.PaymentMode.choices)
    rate_inclusive = forms.BooleanField(
        required=False, label="Purchase rates include GST",
        help_text="Select this only when the supplier's unit rates already include GST.",
    )
    freight = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0"), initial=0,
        help_text="Added without further GST; review the supplier invoice.",
    )
    adjustment = forms.DecimalField(max_digits=10, decimal_places=2, initial=0)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Party.objects.filter(
            is_active=True, party_type__in=[Party.PartyType.SUPPLIER, Party.PartyType.BOTH]
        ).order_by("name")


class PurchaseLineForm(OpeningStockForm):
    mrp = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0"),
        help_text="MRP per selected unit; it must convert exactly to two decimal places per middle pack.",
    )
    sale_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Tax-exclusive sale rate per selected unit; the base-unit rate is rounded to four decimal places.",
    )
    unit = forms.ChoiceField(choices=[("", "---------"), *PurchaseItem.BillingUnit.choices], initial="")
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity")
    purchase_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Supplier rate per selected unit, using the invoice's inclusive/exclusive setting",
    )
    discount_pct = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"),
        required=False, initial=0, label="Discount pct (optional)",
    )
    gst_rate = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"),
        required=False, label="GST rate (optional; defaults to product rate)",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].label = "Select product"

    def clean_discount_pct(self):
        return self.cleaned_data.get("discount_pct") or Decimal("0")

    def clean_gst_rate(self):
        value = self.cleaned_data.get("gst_rate")
        if value is not None:
            return value
        product = self.cleaned_data.get("product")
        return product.effective_gst_rate if product else None

PurchaseLineFormSet = formset_factory(
    PurchaseLineForm, extra=0, min_num=1, validate_min=True, max_num=100, validate_max=True
)


class PurchaseReturnForm(SalesReturnForm):
    reason = forms.ChoiceField(choices=PurchaseReturn.ReturnReason.choices)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class UnlinkedExpiryReturnForm(forms.Form):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    supplier = forms.ModelChoiceField(queryset=Party.unscoped_objects.none())
    return_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    quantity = forms.IntegerField(min_value=1)
    unit = forms.ChoiceField(choices=[("", "---------"), *PurchaseItem.BillingUnit.choices])
    rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Supplier-confirmed tax-exclusive credit rate per selected unit.",
    )
    discount_pct = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"),
        required=False, initial=0, label="Discount pct (optional)",
    )
    gst_rate = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100")
    )
    invoice_type = forms.ChoiceField(choices=PurchaseInvoice.InvoiceType.choices)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, batch=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Party.objects.filter(
            is_active=True, party_type__in=[Party.PartyType.SUPPLIER, Party.PartyType.BOTH]
        ).order_by("name")
        if batch is not None:
            self.fields["unit"].choices = product_unit_choices(batch.product)

    def clean_discount_pct(self):
        return self.cleaned_data.get("discount_pct") or Decimal("0")


class PurchaseReturnItemField(forms.ModelChoiceField):
    def label_from_instance(self, item):
        return (
            f"{item.product_name} | {item.batch_number} | "
            f"original: {item.qty} + {item.free_qty} free ({item.billing_unit_label})"
        )


class PurchaseReturnLineForm(forms.Form):
    item = PurchaseReturnItemField(queryset=PurchaseItem.unscoped_objects.none())
    quantity = forms.IntegerField(min_value=0, initial=0, label="Paid quantity returned")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity returned")

    def __init__(self, *args, invoice, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].queryset = PurchaseItem.objects.filter(invoice=invoice).order_by("created_at", "pk")

    def clean(self):
        data = super().clean()
        if data.get("quantity") == 0 and data.get("free_quantity") == 0:
            raise forms.ValidationError("Enter a paid or free quantity.")
        return data


PurchaseReturnLineFormSet = formset_factory(
    PurchaseReturnLineForm, extra=2, min_num=1, validate_min=True, max_num=100, validate_max=True
)
