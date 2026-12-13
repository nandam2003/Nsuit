from decimal import Decimal
from uuid import uuid4

from django import forms
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.forms import formset_factory
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id

from nmed.catalog.models import Product
from nmed.catalog.widgets import ProductUnitSelect
from nmed.inventory.models import Batch
from nmed.parties.models import Party

from .models import SalesInvoice, SalesItem


def customer_current_balance(party):
    opening = (
        party.opening_balance
        if not party.opening_balance_date or party.opening_balance_date <= timezone.localdate()
        else Decimal("0")
    )
    return opening + party.total_debit - party.total_credit


class CustomerChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, party):
        balance = customer_current_balance(party)
        if party.party_type == Party.PartyType.DOCTOR:
            license_status = "registration on file" if party.medical_reg_no else "registration missing"
        else:
            license_status = "DL on file" if party.dl_no_20b and party.dl_no_21b else "DL incomplete"
        limit = f" | credit limit {party.credit_limit}" if party.credit_limit > 0 else ""
        warning = " (limit reached)" if party.credit_limit > 0 and balance >= party.credit_limit else ""
        return f"{party.name} | balance {balance:.2f}{limit}{warning} | {license_status}"


class SalesEntryForm(forms.Form):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    customer = CustomerChoiceField(queryset=Party.unscoped_objects.none())
    bill_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    invoice_type = forms.ChoiceField(choices=SalesInvoice.InvoiceType.choices)
    payment_mode = forms.ChoiceField(choices=SalesInvoice.PaymentMode.choices)
    bill_discount_pct = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), initial=0,
        help_text="Applied after line discounts and before GST",
    )
    freight = forms.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0"), initial=0)
    adjustment = forms.DecimalField(max_digits=10, decimal_places=2, initial=0)
    message = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tenant_id = get_current_tenant_id()
        money = DecimalField(max_digits=14, decimal_places=2)
        zero = Value(Decimal("0"), output_field=money)
        ledger_filter = Q(ledger_entries__tenant_id=tenant_id, ledger_entries__entry_date__lte=timezone.localdate())
        self.fields["customer"].queryset = Party.objects.filter(
            is_active=True,
            party_type__in=[Party.PartyType.MEDICAL_SHOP, Party.PartyType.DOCTOR, Party.PartyType.BOTH],
        ).annotate(
            total_debit=Coalesce(Sum("ledger_entries__debit", filter=ledger_filter), zero),
            total_credit=Coalesce(Sum("ledger_entries__credit", filter=ledger_filter), zero),
        ).order_by("name")


class SellableBatchField(forms.ModelChoiceField):
    def label_from_instance(self, batch):
        return f"{batch.batch_number} [MRP: ₹{batch.mrp}] (EXP: {batch.expiry_date:%d/%m/%Y})"


class BatchSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        batch = getattr(value, "instance", None)
        if batch is not None:
            option["attrs"].update({
                "data-base-rate": str(batch.sale_rate),
                "data-units-per-strip": str(batch.product.units_per_strip),
                "data-strips-per-box": str(batch.product.strips_per_box),
                "data-base-unit": batch.product.base_unit_label,
                "data-middle-unit": batch.product.middle_pack_label,
                "data-outer-unit": batch.product.outer_pack_label,
                "data-product-id": str(batch.product_id),
                "data-available-stock": str(batch.current_qty),
            })
        return option


class SalesLineForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.unscoped_objects.none(), widget=ProductUnitSelect,
        required=False, label="Select product",
    )
    batch = SellableBatchField(queryset=Batch.unscoped_objects.none(), widget=BatchSelect)
    unit = forms.ChoiceField(choices=[("", "---------"), *SalesItem.BillingUnit.choices], initial="")
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity")
    rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Tax-exclusive rate per selected unit",
    )
    discount_pct = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), initial=0
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(is_active=True).select_related(
            "manufacturer"
        ).order_by("name")
        self.fields["batch"].queryset = Batch.objects.filter(
            current_qty__gt=0, quarantine=False, expiry_date__gte=timezone.localdate(),
            product__is_active=True, product__tenant_id=get_current_tenant_id(),
        ).select_related(
            "tenant", "product", "product__manufacturer", "product__hsn"
        ).order_by("expiry_date", "product__name", "batch_number")

    def clean(self):
        data = super().clean()
        product, batch = data.get("product"), data.get("batch")
        if product and batch and batch.product_id != product.pk:
            self.add_error("batch", "Select a batch for the selected product.")
        return data


SalesLineFormSet = formset_factory(
    SalesLineForm, extra=0, min_num=1, validate_min=True, max_num=100, validate_max=True
)


class SalesReturnForm(forms.Form):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    return_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    reason = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class ReturnItemField(forms.ModelChoiceField):
    def label_from_instance(self, item):
        return (
            f"{item.product_name} | {item.batch_number} | "
            f"original: {item.qty} + {item.free_qty} free ({item.billing_unit_label})"
        )


class SalesReturnLineForm(forms.Form):
    item = ReturnItemField(queryset=SalesItem.unscoped_objects.none())
    quantity = forms.IntegerField(min_value=0, initial=0, label="Paid quantity returned")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity returned")
    quarantine = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, invoice, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].queryset = SalesItem.objects.filter(invoice=invoice).order_by("created_at", "pk")

    def clean(self):
        data = super().clean()
        if data.get("quantity") == 0 and data.get("free_quantity") == 0:
            raise forms.ValidationError("Enter a paid or free quantity.")
        return data


SalesReturnLineFormSet = formset_factory(
    SalesReturnLineForm, extra=2, min_num=1, validate_min=True, max_num=100, validate_max=True
)
