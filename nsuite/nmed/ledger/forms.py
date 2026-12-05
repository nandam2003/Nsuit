from decimal import Decimal
from uuid import uuid4

from django import forms
from django.utils import timezone

from nmed.billing.models import SalesInvoice
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseInvoice

from .models import PaymentVoucher


class VoucherForm(forms.Form):
    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    voucher_type = forms.ChoiceField(choices=PaymentVoucher.VoucherType.choices)
    party = forms.ModelChoiceField(queryset=Party.unscoped_objects.none())
    voucher_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    payment_mode = forms.ChoiceField(choices=PaymentVoucher.PaymentMode.choices)
    reference_no = forms.CharField(max_length=50, required=False)
    bank_name = forms.CharField(max_length=100, required=False)
    narration = forms.CharField(max_length=255, required=False)
    invoice = forms.ModelChoiceField(
        queryset=SalesInvoice.unscoped_objects.none(), required=False,
        help_text="Optional: allocate some or all of a customer receipt to this credit invoice.",
    )
    allocation_amount = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False
    )
    purchase_invoice = forms.ModelChoiceField(
        queryset=PurchaseInvoice.unscoped_objects.none(), required=False,
        help_text="Optional: allocate some or all of a supplier payment to this credit purchase.",
    )
    purchase_allocation_amount = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(is_active=True).order_by("name")
        self.fields["invoice"].queryset = SalesInvoice.objects.filter(
            status=SalesInvoice.Status.FINAL, payment_mode=SalesInvoice.PaymentMode.CREDIT
        ).select_related("customer").order_by("-bill_date", "bill_number")
        self.fields["purchase_invoice"].queryset = PurchaseInvoice.objects.filter(
            status=PurchaseInvoice.Status.FINAL, payment_mode=PurchaseInvoice.PaymentMode.CREDIT
        ).select_related("supplier").order_by("-bill_date", "bill_number")

    def clean(self):
        data = super().clean()
        invoice = data.get("invoice")
        allocation = data.get("allocation_amount")
        if bool(invoice) != (allocation is not None):
            raise forms.ValidationError("Select an invoice and enter an allocation amount together.")
        if invoice and data.get("voucher_type") != PaymentVoucher.VoucherType.RECEIPT:
            raise forms.ValidationError("Only customer receipts can be allocated to invoices.")
        purchase = data.get("purchase_invoice")
        purchase_amount = data.get("purchase_allocation_amount")
        if bool(purchase) != (purchase_amount is not None):
            raise forms.ValidationError("Select a purchase and enter an allocation amount together.")
        if purchase and data.get("voucher_type") != PaymentVoucher.VoucherType.PAYMENT:
            raise forms.ValidationError("Only supplier payments can be allocated to purchases.")
        return data
