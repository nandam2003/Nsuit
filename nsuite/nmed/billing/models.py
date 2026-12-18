"""
nmed.billing – SalesInvoice, SalesItem, SalesReturn, SalesReturnItem.

Sales rates are always tax-exclusive (confirmed).
Bill-level discount is supported (confirmed) in addition to per-line Dis%.
Free qty ("Dis Qty") shown as separate column (confirmed).
"""
from django.db import models
from nsuite_core.models import TenantModel


class SalesInvoice(TenantModel):
    """
    One sales invoice (Tax Invoice or Bill of Supply).

    Status lifecycle: DRAFT → FINAL → (CANCELLED)
    Stock is deducted and ledger is posted only on FINAL.
    Totals are immutable once FINAL.
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        FINAL = "FINAL", "Finalised"
        CANCELLED = "CANCELLED", "Cancelled"

    class InvoiceType(models.TextChoices):
        TAX_INVOICE = "TAX_INVOICE", "Tax Invoice"
        BILL_OF_SUPPLY = "BILL_OF_SUPPLY", "Bill of Supply"

    class PaymentMode(models.TextChoices):
        CREDIT = "CREDIT", "Credit"
        CASH = "CASH", "Cash"
        UPI = "UPI", "UPI / Bank Transfer"

    customer = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="sales_invoices",
        limit_choices_to={"party_type__in": ["MEDICAL_SHOP", "DOCTOR", "BOTH"]},
    )

    invoice_type = models.CharField(
        max_length=20,
        choices=InvoiceType.choices,
        default=InvoiceType.TAX_INVOICE,
    )
    bill_number = models.CharField(max_length=30, blank=True, db_index=True)
    bill_date = models.DateField(db_index=True)
    submission_key = models.UUIDField(null=True, blank=True, editable=False)

    payment_mode = models.CharField(
        max_length=15,
        choices=PaymentMode.choices,
        default=PaymentMode.CREDIT,
    )
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT)

    # Bill-level discount (applied after all line totals are summed)
    bill_discount_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Overall discount % applied after line discounts and before GST",
    )
    bill_discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Totals (snapshot — immutable once FINAL)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    line_discount_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_discount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="line_discount_total + bill_discount_amount",
    )
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    freight_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    adjustment_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    round_off = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Counts
    total_items = models.PositiveIntegerField(default=0)
    total_units = models.PositiveIntegerField(
        default=0,
        help_text="Sum of (qty + free_qty) across all items",
    )

    # PDF
    message = models.CharField(max_length=255, blank=True)
    pdf_path = models.CharField(max_length=500, blank=True, help_text="Local path or S3 key")
    agency_snapshot = models.JSONField(default=dict, blank=True)
    customer_snapshot = models.JSONField(default=dict, blank=True)

    # Cancellation
    cancelled_by = models.ForeignKey(
        "nsuite_core.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Sales Invoice"
        verbose_name_plural = "Sales Invoices"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "submission_key"], name="unique_sale_submission_per_tenant"),
        ]
        indexes = [
            models.Index(fields=["tenant", "bill_date"]),
            models.Index(fields=["tenant", "customer"]),
            models.Index(fields=["tenant", "status"]),
            models.Index(fields=["tenant", "bill_number"]),
        ]

    def __str__(self):
        return f"Invoice {self.bill_number or 'DRAFT'} | {self.customer.name}"


class SalesItem(TenantModel):
    """
    One line item of a SalesInvoice.
    All amounts and product details are snapshotted at posting time
    so historical invoices remain unchanged even if master data is edited.
    """

    invoice = models.ForeignKey(
        SalesInvoice,
        on_delete=models.CASCADE,
        related_name="items",
    )
    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.PROTECT,
        related_name="sales_items",
        null=True,
        blank=True,
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        related_name="sales_items",
        null=True,
        blank=True,
    )

    # Denormalised product snapshots
    product_name = models.CharField(max_length=200)
    mfr_code = models.CharField(max_length=15)
    hsn_code = models.CharField(max_length=12, blank=True)
    pack_display = models.CharField(max_length=30, blank=True)
    unit_label = models.CharField(max_length=30, blank=True, default="")

    # Batch snapshots
    batch_number = models.CharField(max_length=50, blank=True, default="")
    expiry_date = models.DateField(null=True, blank=True)
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Quantities
    qty = models.PositiveIntegerField(help_text="Billed qty")
    free_qty = models.PositiveIntegerField(
        default=0,
        help_text="Free/scheme qty ('Dis Qty') — deducted from stock, billed at ₹0",
    )
    unpacked_qty = models.PositiveIntegerField(default=0)
    unpacked_free_qty = models.PositiveIntegerField(default=0)

    # Pricing (tax-exclusive — GST applied on top)
    rate = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        help_text="PTR/PTS per item/pack (tax-exclusive)",
    )

    # Per-line discount
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Tax amounts
    taxable_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Sales Item"
        verbose_name_plural = "Sales Items"

    def __str__(self):
        return f"{self.product_name} × {self.qty} {self.billing_unit_label} [{self.invoice.bill_number}]"

    @property
    def billing_unit_label(self):
        return self.unit_label or "Unit"


class SalesItemConsumption(TenantModel):
    """Tracks exact batch deductions for a SalesItem (supports standard, pack, and kit items)."""

    sales_item = models.ForeignKey(
        SalesItem,
        on_delete=models.CASCADE,
        related_name="consumptions",
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        related_name="sales_consumptions",
    )
    qty_deducted = models.PositiveIntegerField()

    class Meta:
        verbose_name = "Sales Item Consumption"


class SalesReturn(TenantModel):
    """
    Credit Note issued when a customer returns goods.
    Can be a partial return (line level).
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        FINAL = "FINAL", "Finalised"
        CANCELLED = "CANCELLED", "Cancelled"

    original_invoice = models.ForeignKey(
        SalesInvoice,
        on_delete=models.PROTECT,
        related_name="returns",
    )
    customer = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="sales_returns",
    )

    credit_note_number = models.CharField(max_length=30, blank=True, db_index=True)
    credit_note_date = models.DateField()
    submission_key = models.UUIDField(null=True, blank=True, editable=False)
    reason = models.TextField(blank=True)
    agency_snapshot = models.JSONField(default=dict, blank=True)
    customer_snapshot = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT)

    # Totals
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Sales Return (Credit Note)"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "submission_key"], name="unique_sales_return_submission"),
        ]


class SalesReturnItem(TenantModel):
    """One returned line from a SalesReturn."""

    return_invoice = models.ForeignKey(
        SalesReturn,
        on_delete=models.CASCADE,
        related_name="items",
    )
    original_item = models.ForeignKey(
        SalesItem,
        on_delete=models.PROTECT,
        related_name="return_items",
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        related_name="sales_return_items",
        null=True,
        blank=True,
    )

    product_name = models.CharField(max_length=200)
    batch_number = models.CharField(max_length=50, blank=True, default="")
    expiry_date = models.DateField(null=True, blank=True)

    unit_label = models.CharField(max_length=30, blank=True, default="")
    qty_returned = models.PositiveIntegerField()
    unpacked_qty_returned = models.PositiveIntegerField(default=0)
    free_qty_returned = models.PositiveIntegerField(default=0)
    unpacked_free_qty_returned = models.PositiveIntegerField(default=0)

    rate = models.DecimalField(max_digits=10, decimal_places=4)
    taxable_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Returned to quarantine or directly back to saleable stock?
    quarantine_on_return = models.BooleanField(
        default=False,
        help_text="If True, returned stock goes into quarantine for inspection",
    )

    class Meta:
        verbose_name = "Sales Return Item"

    @property
    def billing_unit_label(self):
        return self.unit_label or "Unit"
