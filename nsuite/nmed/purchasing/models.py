"""
nmed.purchasing – PurchaseInvoice, PurchaseItem, PurchaseReturn, PurchaseReturnItem.

Purchase rates have a configurable toggle: tax-inclusive or tax-exclusive.
The toggle (purchase_rate_inclusive) lives on the PurchaseInvoice level
so each purchase entry can be set appropriately.
"""
from django.db import models
from nsuite_core.models import TenantModel


class PurchaseInvoice(TenantModel):
    """
    Records goods received from a supplier.
    Creates / updates Batch rows and posts to supplier PartyLedger.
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

    supplier = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="purchase_invoices",
        limit_choices_to={"party_type__in": ["SUPPLIER", "BOTH"]},
    )

    # Our internal reference
    bill_number = models.CharField(max_length=30, blank=True, db_index=True)
    bill_date = models.DateField(db_index=True)

    # Supplier's original invoice
    supplier_invoice_no = models.CharField(max_length=50, blank=True)
    supplier_invoice_date = models.DateField(null=True, blank=True)

    invoice_type = models.CharField(
        max_length=20,
        choices=InvoiceType.choices,
        default=InvoiceType.TAX_INVOICE,
    )
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT)
    payment_mode = models.CharField(
        max_length=15,
        choices=PaymentMode.choices,
        default=PaymentMode.CREDIT,
    )

    # Tax rate convention: does the purchase rate INCLUDE GST?
    purchase_rate_inclusive = models.BooleanField(
        default=False,
        help_text=(
            "True = supplier quoted rates include GST (back-calculate taxable). "
            "False = rates are tax-exclusive (add GST on top). "
            "Toggle per purchase entry."
        ),
    )

    # Totals (snapshot — immutable once FINAL)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    freight_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    adjustment_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    round_off = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    notes = models.TextField(blank=True)
    agency_snapshot = models.JSONField(default=dict, blank=True)
    supplier_snapshot = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Purchase Invoice"
        verbose_name_plural = "Purchase Invoices"
        indexes = [
            models.Index(fields=["tenant", "bill_date"]),
            models.Index(fields=["tenant", "supplier"]),
            models.Index(fields=["tenant", "status"]),
        ]

    def __str__(self):
        return f"Purchase {self.bill_number or 'DRAFT'} | {self.supplier.name}"


class PurchaseItem(TenantModel):
    """
    One line of a PurchaseInvoice. All amounts snapshotted at posting time.
    """

    class BillingUnit(models.TextChoices):
        BOX = "BOX", "Box / Carton"
        STRIP = "STRIP", "Strip / Sheet"
        UNIT = "UNIT", "Unit (Tablet/Capsule/ml)"

    invoice = models.ForeignKey(
        PurchaseInvoice,
        on_delete=models.CASCADE,
        related_name="items",
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        related_name="purchase_items",
        null=True,
        blank=True,
        help_text="Populated on finalisation",
    )

    # Snapshots (so historical records survive master data edits)
    product_name = models.CharField(max_length=200)
    mfr_code = models.CharField(max_length=15)
    hsn_code = models.CharField(max_length=12, blank=True)
    pack_display = models.CharField(max_length=30, blank=True)
    batch_number = models.CharField(max_length=50)
    expiry_date = models.DateField()
    mrp = models.DecimalField(max_digits=10, decimal_places=2)

    # Quantities
    billing_unit = models.CharField(
        max_length=10,
        choices=BillingUnit.choices,
        default=BillingUnit.STRIP,
    )
    qty = models.PositiveIntegerField(help_text="Billed qty in billing_unit")
    free_qty = models.PositiveIntegerField(default=0, help_text="Free/scheme qty in billing_unit")

    # Rate is quoted in the convention selected on the invoice.
    purchase_rate = models.DecimalField(max_digits=10, decimal_places=4)
    discount_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    taxable_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Computed base units (stored for stock movement)
    qty_in_base_units = models.PositiveIntegerField(default=0)
    free_qty_in_base_units = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Purchase Item"

    def __str__(self):
        return f"{self.product_name} × {self.qty} {self.billing_unit_label}"

    @property
    def billing_unit_label(self):
        return self.batch.product.unit_label(self.billing_unit) if self.batch_id else self.get_billing_unit_display()


class PurchaseReturn(TenantModel):
    """
    Debit Note raised against a supplier when returning goods or expired stock.
    """

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        FINAL = "FINAL", "Finalised"
        CANCELLED = "CANCELLED", "Cancelled"

    class ReturnReason(models.TextChoices):
        EXPIRY = "EXPIRY", "Expired Stock"
        DAMAGED = "DAMAGED", "Damaged / Broken"
        QUALITY = "QUALITY", "Quality Issue"
        EXCESS = "EXCESS", "Excess Supply"
        OTHER = "OTHER", "Other"

    original_invoice = models.ForeignKey(
        PurchaseInvoice,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="returns",
        help_text="Original purchase invoice being returned (may be blank for expiry returns)",
    )
    supplier = models.ForeignKey(
        "parties.Party",
        on_delete=models.PROTECT,
        related_name="purchase_returns",
    )

    debit_note_number = models.CharField(max_length=30, blank=True, db_index=True)
    debit_note_date = models.DateField()
    submission_key = models.UUIDField(null=True, blank=True, editable=False)
    reason = models.CharField(max_length=20, choices=ReturnReason.choices, default=ReturnReason.EXPIRY)
    notes = models.TextField(blank=True)
    agency_snapshot = models.JSONField(default=dict, blank=True)
    supplier_snapshot = models.JSONField(default=dict, blank=True)

    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DRAFT)

    # Totals
    taxable_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Purchase Return (Debit Note)"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "submission_key"], name="unique_purchase_return_submission"),
        ]


class PurchaseReturnItem(TenantModel):
    """One line of a PurchaseReturn."""

    return_invoice = models.ForeignKey(
        PurchaseReturn,
        on_delete=models.CASCADE,
        related_name="items",
    )
    original_item = models.ForeignKey(
        PurchaseItem, on_delete=models.PROTECT, null=True, blank=True, related_name="return_items"
    )
    batch = models.ForeignKey(
        "inventory.Batch",
        on_delete=models.PROTECT,
        related_name="purchase_return_items",
    )

    product_name = models.CharField(max_length=200)
    batch_number = models.CharField(max_length=50)
    expiry_date = models.DateField()

    billing_unit = models.CharField(max_length=10, default="STRIP")
    qty = models.PositiveIntegerField()
    qty_in_base_units = models.PositiveIntegerField(default=0)
    free_qty = models.PositiveIntegerField(default=0)
    free_qty_in_base_units = models.PositiveIntegerField(default=0)

    purchase_rate = models.DecimalField(max_digits=10, decimal_places=4)
    taxable_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    cgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    sgst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    igst_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Purchase Return Item"

    @property
    def billing_unit_label(self):
        return self.batch.product.unit_label(self.billing_unit)
