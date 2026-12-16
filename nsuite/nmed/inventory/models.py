"""
nmed.inventory – Batch and StockMovement models.

Batch    → one physical batch of a product (batch_number + expiry + MRP).
           current_qty stored in BASE UNITS (tablets/capsules/ml).
           CheckConstraint prevents negative stock at DB level.

StockMovement → immutable audit log of every stock in/out event.
                Never delete or update; only insert.
"""
from django.db import models
from nsuite_core.models import TenantModel


class Batch(TenantModel):
    """
    One received batch of a product identified by (product, batch_number, mrp).

    Key design decisions:
    - current_qty is in BASE UNITS (tablets/capsules/ml).
    - expiry_date stores the printed expiry date. If only MM/YY is known,
      use the last day of that month (e.g. "08/27" → 2027-08-31).
    - quarantine=True blocks the batch from billing regardless of expiry.
    - A DB CheckConstraint (current_qty >= 0) prevents negative stock even
      if application logic has a bug.
    - Different MRPs of the same batch_number create separate Batch rows
      (they are distinct sellable lots in pharma wholesale).
    """

    product = models.ForeignKey(
        "catalog.Product",
        on_delete=models.PROTECT,
        related_name="batches",
        db_index=True,
    )

    batch_number = models.CharField(max_length=50)

    expiry_date = models.DateField(db_index=True)

    mrp = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="MRP printed on the strip (GST-inclusive)",
    )

    # Rates (tax-exclusive — GST is added on top during billing/purchase)
    purchase_rate = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        help_text="Net purchase rate per stocked unit (tax-exclusive)",
    )
    sale_rate = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        help_text="Default PTR/PTS per stocked unit (tax-exclusive)",
    )

    # Stock (in product's stocked unit)
    current_qty = models.IntegerField(
        default=0,
        help_text="Stock in product's stocked unit. Never negative.",
    )

    # Quarantine
    quarantine = models.BooleanField(
        default=False,
        help_text="Quarantined stock cannot be sold or transferred",
    )
    quarantine_reason = models.CharField(max_length=255, blank=True)
    quarantine_date = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = "Batch"
        verbose_name_plural = "Batches"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "product", "batch_number", "mrp"],
                name="unique_batch_per_product_mrp",
            ),
            models.CheckConstraint(
                condition=models.Q(current_qty__gte=0),
                name="non_negative_batch_stock",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "product", "expiry_date"]),
            models.Index(fields=["tenant", "expiry_date"]),
            models.Index(fields=["tenant", "quarantine"]),
        ]

    def __str__(self):
        from nsuite_core.utils.dates import format_expiry
        return (
            f"{self.product.name} | Batch {self.batch_number} "
            f"| Exp {format_expiry(self.expiry_date)} | Qty {self.current_qty}"
        )

    @property
    def is_expired(self) -> bool:
        from django.utils import timezone
        return self.expiry_date < timezone.localdate()

    @property
    def days_to_expiry(self) -> int:
        from django.utils import timezone
        return (self.expiry_date - timezone.localdate()).days

    @property
    def expiry_status(self) -> str:
        """Returns: 'EXPIRED', 'CRITICAL', 'SHORT', 'OK'"""
        days = self.days_to_expiry
        if days < 0:
            return "EXPIRED"
        if days <= self.tenant.critical_expiry_days:
            return "CRITICAL"
        if days <= self.tenant.short_expiry_days:
            return "SHORT"
        return "OK"

    def is_sellable(self) -> bool:
        """True only if stock > 0, not expired, not quarantined."""
        return self.current_qty > 0 and not self.is_expired and not self.quarantine

    def clean(self):
        super().clean()
        if self.product_id and self.product.is_composite:
            from django.core.exceptions import ValidationError

            raise ValidationError("Batches cannot be created for composite products.")


class StockMovement(TenantModel):
    """
    Immutable audit trail of every stock change for a batch.
    Insert only — never update or delete existing movements.

    qty_change:
      +ve → stock IN  (PURCHASE, OPENING, SALE_RETURN, PURCHASE_RETURN released)
      -ve → stock OUT (SALE, PURCHASE_RETURN, EXPIRY_RETURN, ADJUSTMENT out)
    """

    class MovementType(models.TextChoices):
        PURCHASE = "PURCHASE", "Purchase Inward"
        OPENING = "OPENING", "Opening Stock"
        SALE = "SALE", "Sales Outward"
        SALE_RETURN = "SALE_RETURN", "Sales Return"
        PURCHASE_RETURN = "PURCHASE_RETURN", "Purchase Return"
        EXPIRY_RETURN = "EXPIRY_RETURN", "Expiry Return"
        ADJUSTMENT_IN = "ADJUSTMENT_IN", "Stock Adjustment (In)"
        ADJUSTMENT_OUT = "ADJUSTMENT_OUT", "Stock Adjustment (Out)"
        QUARANTINE_RELEASE = "QUARANTINE_RELEASE", "Quarantine Release"

    batch = models.ForeignKey(
        Batch,
        on_delete=models.PROTECT,
        related_name="movements",
        db_index=True,
    )
    movement_type = models.CharField(max_length=20, choices=MovementType.choices)
    qty_change = models.IntegerField(
        help_text="Positive = stock in, Negative = stock out (in base units)"
    )

    # Reference to the source document (UUID of invoice / return / adjustment)
    reference_id = models.UUIDField(null=True, blank=True, db_index=True)
    reference_type = models.CharField(
        max_length=30,
        blank=True,
        help_text="e.g. 'SalesInvoice', 'PurchaseInvoice', 'SalesReturn'",
    )
    reference_number = models.CharField(max_length=30, blank=True)

    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        verbose_name = "Stock Movement"
        verbose_name_plural = "Stock Movements"
        indexes = [
            models.Index(fields=["tenant", "batch", "movement_type"]),
            models.Index(fields=["tenant", "reference_id"]),
            models.Index(fields=["tenant", "created_at"]),
        ]

    def __str__(self):
        sign = "+" if self.qty_change > 0 else ""
        return f"{self.batch.batch_number} {sign}{self.qty_change} [{self.movement_type}]"


class QuarantinedStock(TenantModel):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="quarantined_returns")
    quantity = models.PositiveIntegerField()
    source_return_item_id = models.UUIDField(db_index=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="positive_quarantined_stock"),
            models.UniqueConstraint(
                fields=["source_return_item_id", "batch"],
                name="unique_quarantine_per_return_item_batch",
            ),
        ]
