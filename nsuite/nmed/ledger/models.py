"""
nmed.ledger – PartyLedgerEntry and PaymentVoucher.

Double-entry party ledger:
  SALE posted    → Debit customer (they owe us)
  PURCHASE posted → Credit supplier (we owe them)
  Receipt        → Credit customer (they paid)
  Payment        → Debit supplier (we paid)
  Credit Note    → Credit customer (we owe them back)
  Debit Note     → Debit supplier (they owe us)
"""

from django.db import models
from nsuite_core.models import TenantModel


class PartyLedgerEntry(TenantModel):
    """
    One double-entry ledger line for a party.
    Running balance is stored to allow fast outstanding queries.
    (Positive running_balance = party owes us; Negative = we owe party)
    """

    class EntryType(models.TextChoices):
        OPENING = "OPENING", "Opening Balance"
        SALE = "SALE", "Sales Invoice"
        PURCHASE = "PURCHASE", "Purchase Invoice"
        RECEIPT = "RECEIPT", "Payment Received"
        PAYMENT = "PAYMENT", "Payment Made"
        CREDIT_NOTE = "CREDIT_NOTE", "Credit Note (Sales Return)"
        DEBIT_NOTE = "DEBIT_NOTE", "Debit Note (Purchase Return)"
        ADJUSTMENT = "ADJUSTMENT", "Manual Adjustment"
        REFUND = "REFUND", "Customer Refund"

    party = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="ledger_entries",
        db_index=True,
    )
    entry_date = models.DateField(db_index=True)
    entry_type = models.CharField(max_length=20, choices=EntryType.choices)
    reference_no = models.CharField(max_length=50, blank=True, db_index=True)
    reference_id = models.UUIDField(null=True, blank=True, db_index=True)

    debit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    running_balance = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text="Cumulative balance after this entry. Positive = party owes us.",
    )
    narration = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Party Ledger Entry"
        verbose_name_plural = "Party Ledger Entries"
        indexes = [
            models.Index(fields=["tenant", "party", "entry_date"]),
            models.Index(fields=["tenant", "entry_type"]),
        ]
        ordering = ["entry_date", "created_at"]

    def __str__(self):
        return f"{self.party.name} | {self.entry_type} | Dr {self.debit} Cr {self.credit}"


class PaymentVoucher(TenantModel):
    """
    Records a payment/receipt transaction with optional invoice-wise settlement.
    """

    class VoucherType(models.TextChoices):
        RECEIPT = "RECEIPT", "Receipt (Customer Payment)"
        PAYMENT = "PAYMENT", "Payment (Supplier Payment)"
        REFUND = "REFUND", "Refund to Customer"

    class PaymentMode(models.TextChoices):
        CASH = "CASH", "Cash"
        CHEQUE = "CHEQUE", "Cheque"
        UPI = "UPI", "UPI"
        NEFT = "NEFT", "NEFT / RTGS"
        IMPS = "IMPS", "IMPS"

    voucher_type = models.CharField(max_length=15, choices=VoucherType.choices)
    party = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="payment_vouchers",
    )
    voucher_number = models.CharField(max_length=30, blank=True, db_index=True)
    voucher_date = models.DateField(db_index=True)
    submission_key = models.UUIDField(null=True, blank=True, editable=False)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    payment_mode = models.CharField(max_length=10, choices=PaymentMode.choices, default=PaymentMode.CASH)
    reference_no = models.CharField(
        max_length=50,
        blank=True,
        help_text="Cheque number / UTR / UPI ref",
    )
    bank_name = models.CharField(max_length=100, blank=True)
    narration = models.CharField(max_length=255, blank=True)

    # Invoice-wise settlement (many-to-many)
    settled_invoices = models.ManyToManyField(
        "billing.SalesInvoice",
        blank=True,
        related_name="settlements",
        help_text="Invoices fully or partially settled by this payment",
    )

    class Meta:
        verbose_name = "Payment Voucher"
        verbose_name_plural = "Payment Vouchers"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "submission_key"], name="unique_voucher_submission_per_tenant"),
        ]
        indexes = [
            models.Index(fields=["tenant", "voucher_date"]),
            models.Index(fields=["tenant", "party"]),
        ]

    def __str__(self):
        return f"{self.voucher_type} {self.voucher_number} | {self.party.name} | ₹{self.amount}"


class PaymentAllocation(TenantModel):
    voucher = models.ForeignKey(PaymentVoucher, on_delete=models.PROTECT, related_name="allocations")
    invoice = models.ForeignKey(
        "billing.SalesInvoice", on_delete=models.PROTECT, related_name="payment_allocations"
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["voucher", "invoice"], name="unique_voucher_invoice_allocation"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_payment_allocation"),
        ]


class PurchasePaymentAllocation(TenantModel):
    voucher = models.ForeignKey(
        PaymentVoucher, on_delete=models.PROTECT, related_name="purchase_allocations"
    )
    invoice = models.ForeignKey(
        "purchasing.PurchaseInvoice", on_delete=models.PROTECT, related_name="payment_allocations"
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["voucher", "invoice"], name="unique_voucher_purchase_allocation"
            ),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_purchase_allocation"),
        ]
