from decimal import Decimal
from uuid import uuid4

from django import forms
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.forms import formset_factory
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id
from nsuite_core.utils.dates import financial_year_for, fy_start, validate_bill_date

from nmed.catalog.models import Product
from nmed.catalog.widgets import ProductSelect
from nmed.inventory.models import Batch
from nmed.ledger.models import PaymentVoucher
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
        today = timezone.localdate()
        current_fy_start = fy_start(financial_year_for(today))
        self.fields["bill_date"].widget.attrs.update({
            "min": current_fy_start.isoformat(),
            "max": today.isoformat(),
        })
        tenant_id = get_current_tenant_id()
        money = DecimalField(max_digits=14, decimal_places=2)
        zero = Value(Decimal("0"), output_field=money)
        ledger_filter = Q(ledger_entries__tenant_id=tenant_id, ledger_entries__entry_date__lte=today)
        self.fields["customer"].queryset = Party.objects.filter(
            is_active=True,
            party_type__in=[Party.PartyType.MEDICAL_SHOP, Party.PartyType.DOCTOR, Party.PartyType.BOTH],
        ).annotate(
            total_debit=Coalesce(Sum("ledger_entries__debit", filter=ledger_filter), zero),
            total_credit=Coalesce(Sum("ledger_entries__credit", filter=ledger_filter), zero),
        ).order_by("name")

    def clean_bill_date(self):
        bill_date = self.cleaned_data["bill_date"]
        try:
            validate_bill_date(bill_date, today=timezone.localdate(), label="Bill date")
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return bill_date


class SellableBatchField(forms.ModelChoiceField):
    def label_from_instance(self, batch):
        return f"{batch.batch_number} [MRP: ₹{batch.mrp}] (EXP: {batch.expiry_date:%d/%m/%Y})"


class BatchSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        batch = getattr(value, "instance", None)
        if batch is not None:
            option["attrs"].update({
                "data-sale-rate": str(batch.sale_rate),
                "data-unit-label": batch.product.display_unit,
                "data-product-id": str(batch.product_id),
                "data-available-stock": str(batch.current_qty),
                "data-mrp": str(batch.mrp),
            })
        return option


class SalesLineForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.unscoped_objects.none(),
        widget=ProductSelect,
        required=True,
        label="Select product",
    )
    batch = SellableBatchField(
        queryset=Batch.unscoped_objects.none(),
        widget=BatchSelect,
        required=False,
    )
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    free_quantity = forms.IntegerField(min_value=0, initial=0, label="Free quantity")
    rate = forms.DecimalField(
        max_digits=10, decimal_places=4, min_value=Decimal("0"),
        help_text="Tax-exclusive rate per item/pack",
    )
    discount_pct = forms.DecimalField(
        max_digits=5, decimal_places=2, min_value=Decimal("0"), max_value=Decimal("100"), initial=0
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = (
            Product.objects.filter(is_active=True)
            .select_related("manufacturer")
            .prefetch_related("components__component")
            .order_by("name")
        )
        self.fields["batch"].queryset = (
            Batch.objects.filter(
                current_qty__gt=0,
                quarantine=False,
                expiry_date__gte=timezone.localdate(),
                product__is_active=True,
                product__tenant_id=get_current_tenant_id(),
            )
            .select_related("tenant", "product", "product__manufacturer", "product__hsn")
            .order_by("expiry_date", "created_at", "product__name", "batch_number")
        )

    def clean(self):
        data = super().clean()
        product, batch = data.get("product"), data.get("batch")
        if not product:
            return data
        if product.is_composite:
            comps = list(product.components.all())
            if not comps:
                self.add_error("product", "This composite item has no components configured.")
                return data
            if len(comps) == 1:
                comp = comps[0]
                if not batch:
                    self.add_error("batch", "Select a batch for the component item.")
                elif batch.product_id != comp.component_id:
                    self.add_error("batch", f"Select a batch of {comp.component.name}.")
            else:
                # Multi-component kit uses FEFO across component batches
                data["batch"] = None
        else:
            if not batch:
                self.add_error("batch", "Select a batch for the selected product.")
            elif batch.product_id != product.pk:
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


class SalesPaymentForm(forms.Form):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    voucher_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date"}),
        label="Payment Date",
    )
    amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Amount Received (₹)",
    )
    payment_mode = forms.ChoiceField(
        choices=PaymentVoucher.PaymentMode.choices,
        initial=PaymentVoucher.PaymentMode.CASH,
        label="Payment Mode",
    )
    reference_no = forms.CharField(
        max_length=50,
        required=False,
        label="Reference No.",
        widget=forms.TextInput(attrs={"placeholder": "Cheque / UTR / UPI ref (optional)"}),
    )
    bank_name = forms.CharField(
        max_length=100,
        required=False,
        label="Bank Name",
        widget=forms.TextInput(attrs={"placeholder": "Optional"}),
    )
    narration = forms.CharField(
        max_length=255,
        required=False,
        label="Notes",
        widget=forms.TextInput(attrs={"placeholder": "Optional remark"}),
    )

    def __init__(self, *args, invoice=None, outstanding=None, **kwargs):
        self.invoice = invoice
        self.outstanding = outstanding
        super().__init__(*args, **kwargs)
        if invoice is not None and not self.is_bound:
            today = timezone.localdate()
            self.initial.setdefault("voucher_date", max(today, invoice.bill_date))
            if outstanding is not None and outstanding > 0:
                self.initial.setdefault("amount", outstanding)

    def clean_voucher_date(self):
        voucher_date = self.cleaned_data["voucher_date"]
        if self.invoice is not None and voucher_date < self.invoice.bill_date:
            raise forms.ValidationError("Payment date cannot be earlier than the bill date.")
        return voucher_date

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if self.outstanding is not None and amount > self.outstanding:
            raise forms.ValidationError(
                f"Amount cannot exceed the pending balance of ₹{self.outstanding:.2f}."
            )
        return amount
