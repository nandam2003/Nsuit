from decimal import Decimal
from uuid import uuid4

from django import forms
from django.forms import formset_factory
from django.utils import timezone
from nsuite_core.utils.dates import financial_year_for, fy_start, validate_bill_date

from nmed.billing.forms import SalesReturnForm
from nmed.catalog.models import Product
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
        today = timezone.localdate()
        self.fields["bill_date"].widget.attrs.update({
            "min": fy_start(financial_year_for(today)).isoformat(),
            "max": today.isoformat(),
        })
        self.fields["supplier"].queryset = Party.objects.filter(
            is_active=True, party_type__in=[Party.PartyType.SUPPLIER, Party.PartyType.BOTH]
        ).order_by("name")

    def clean_bill_date(self):
        bill_date = self.cleaned_data["bill_date"]
        try:
            validate_bill_date(bill_date, today=timezone.localdate(), label="Bill date")
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return bill_date


class PurchaseLineForm(OpeningStockForm):
    mrp = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0"),
        help_text="MRP per item/pack.",
    )
    sale_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Tax-exclusive sale rate per item/pack.",
    )
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity")
    purchase_rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Supplier rate per item/pack, using the invoice's inclusive/exclusive setting",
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
        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True)
            .select_related("manufacturer")
            .prefetch_related("components__component")
            .order_by("name")
        )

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
    rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Supplier-confirmed tax-exclusive credit rate per unit.",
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
        if batch is not None and not self.is_bound:
            self.initial.setdefault("quantity", batch.current_qty)
            self.initial.setdefault("rate", batch.purchase_rate)
            self.initial.setdefault("gst_rate", batch.product.effective_gst_rate)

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
