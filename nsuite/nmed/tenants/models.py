"""
nmed.tenants – Agency profile, Tenant model, invoice series config.

The Tenant model is NOT a TenantModel (it has no tenant FK to itself).
Every other NMed business model inherits TenantModel which FKs to this.
"""
import uuid

from django.db import models


class Tenant(models.Model):
    """
    One row per medical agency.
    Contains all GST-registered business identity information.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Legal identity
    name = models.CharField(max_length=200, help_text="Legal business name")
    address = models.TextField(blank=True, default="", help_text="Full registered address")
    phone = models.CharField(max_length=30, blank=True, default="")
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)

    # GST / Drug License
    gstin = models.CharField(max_length=15, blank=True, help_text="15-character GSTIN")
    state_code = models.CharField(
        max_length=2,
        default="37",
        help_text="2-digit GST state code (37=AP, 36=TS, 33=TN …)",
    )
    dl_no_20b = models.CharField(
        max_length=100,
        blank=True,
        help_text="Drug License No. 20B (general wholesale)",
    )
    dl_no_21b = models.CharField(
        max_length=100,
        blank=True,
        help_text="Drug License No. 21B (Schedule C/C1 biologicals)",
    )
    pan_no = models.CharField(max_length=10, blank=True)

    # Invoice defaults
    class InvoiceType(models.TextChoices):
        TAX_INVOICE = "TAX_INVOICE", "Tax Invoice"
        BILL_OF_SUPPLY = "BILL_OF_SUPPLY", "Bill of Supply"

    default_invoice_type = models.CharField(
        max_length=20,
        choices=InvoiceType.choices,
        default=InvoiceType.TAX_INVOICE,
    )

    # Invoice series prefix (configurable, e.g., "INV", "NM", "SA")
    invoice_prefix = models.CharField(
        max_length=10,
        default="INV",
        help_text="Prefix for sales bill numbers e.g. INV → INV-001",
    )
    purchase_prefix = models.CharField(max_length=10, default="PUR")
    credit_note_prefix = models.CharField(max_length=10, default="CN")
    debit_note_prefix = models.CharField(max_length=10, default="DN")

    # Expiry thresholds (days)
    short_expiry_days = models.PositiveIntegerField(
        default=90,
        help_text="Amber warning: batches expiring within this many days",
    )
    critical_expiry_days = models.PositiveIntegerField(
        default=30,
        help_text="Red warning: batches expiring within this many days",
    )
    enforce_credit_limit = models.BooleanField(
        default=False,
        help_text="Block credit sales when the customer's projected balance exceeds their credit limit",
    )

    # Bank details for PDF
    bank_name = models.CharField(max_length=100, blank=True)
    bank_account_no = models.CharField(max_length=30, blank=True)
    bank_ifsc = models.CharField(max_length=15, blank=True)
    bank_branch = models.CharField(max_length=100, blank=True)

    # Invoice footer
    footer_message = models.CharField(
        max_length=255,
        blank=True,
        help_text="Printed at the bottom of every invoice",
    )
    logo = models.ImageField(upload_to="logos/", null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Tenant (Agency)"
        verbose_name_plural = "Tenants (Agencies)"

    def __str__(self):
        return self.name


class InvoiceSequence(models.Model):
    """
    Tracks the last-used sequence number for each document type per tenant per FY.
    Locked with select_for_update() during finalization to guarantee uniqueness.
    """

    class SeriesType(models.TextChoices):
        SALE = "SALE", "Sales Invoice"
        PURCHASE = "PURCHASE", "Purchase Invoice"
        CREDIT_NOTE = "CREDIT_NOTE", "Credit Note (Sales Return)"
        DEBIT_NOTE = "DEBIT_NOTE", "Debit Note (Purchase/Expiry Return)"
        RECEIPT = "RECEIPT", "Customer Receipt"
        PAYMENT = "PAYMENT", "Supplier Payment"
        REFUND = "REFUND", "Customer Refund"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="sequences")
    financial_year = models.CharField(max_length=9, help_text="e.g. '2026-27'")
    series_type = models.CharField(max_length=20, choices=SeriesType.choices)
    prefix = models.CharField(max_length=10, default="")
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = ("tenant", "financial_year", "series_type")
        verbose_name = "Invoice Sequence"

    def __str__(self):
        return f"{self.prefix}-{self.financial_year}-{self.last_number:04d}"

    def next_number(self) -> str:
        """
        Increment and return the next formatted bill number.
        MUST be called inside a select_for_update() transaction.
        """
        self.last_number += 1
        self.save(update_fields=["last_number"])
        return f"{self.prefix}-{self.financial_year}-{self.last_number:04d}"
