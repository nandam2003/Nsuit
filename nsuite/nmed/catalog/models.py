"""
nmed.catalog – Manufacturer, HSN Code, Product, ProductComponent.

Standard Item (Product, is_composite=False):
  Represents the exact unit you stock, buy, and sell (e.g., "Paracetamol 650 Strip").
  Batch.current_qty, purchase_rate, sale_rate, and mrp are all in this product's unit.

Composite Item (Product, is_composite=True):
  A pack, box, or bundle built from standard items via ProductComponent
  (e.g., "Paracetamol 650 Box" -> 10 x "Paracetamol 650 Strip").
  - Purchasing a single-component composite unpacks on receipt into the component's Batch.
  - Selling a composite deducts component quantities from the underlying component Batches.
"""
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from nsuite_core.models import TenantModel


class Manufacturer(TenantModel):
    """
    Medicine manufacturer / brand owner.
    short_code is printed in the MFR column on bills (e.g., CIPLA, SUN, AUR).
    """

    name = models.CharField(max_length=150)
    short_code = models.CharField(
        max_length=15,
        help_text="Abbreviated code printed on bills (e.g., CIPLA, SUN)",
    )
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Manufacturer"
        verbose_name_plural = "Manufacturers"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "short_code"],
                name="unique_mfr_code_per_tenant",
            )
        ]

    def __str__(self):
        return f"{self.short_code} – {self.name}"


class HsnCode(TenantModel):
    """
    HSN (Harmonised System of Nomenclature) code with GST rate.
    Products can override the HSN GST rate individually.
    """

    code = models.CharField(max_length=12)
    description = models.CharField(max_length=255)
    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        help_text="GST rate % (e.g., 12.00 for 12%)",
    )

    class Meta:
        verbose_name = "HSN Code"
        verbose_name_plural = "HSN Codes"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                name="unique_hsn_per_tenant",
            )
        ]

    def __str__(self):
        return f"{self.code} ({self.gst_rate}%)"


class Product(TenantModel):
    """
    A medicine / pharmaceutical product.

    Standard items (is_composite=False) are stocked directly in Batch.
    Composite items (is_composite=True) define their bill-of-materials via ProductComponent.
    """

    class ScheduleType(models.TextChoices):
        GENERAL = "GENERAL", "General"
        H = "H", "Schedule H"
        H1 = "H1", "Schedule H1"
        X = "X", "Schedule X (Narcotic)"

    # Identity
    name = models.CharField(max_length=200, db_index=True)
    short_code = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Optional custom quick-entry code (e.g., PCM, DOLO650, AMOX)",
    )
    manufacturer = models.ForeignKey(
        Manufacturer,
        on_delete=models.PROTECT,
        related_name="products",
    )
    hsn = models.ForeignKey(
        HsnCode,
        on_delete=models.PROTECT,
        related_name="products",
        null=True,
        blank=True,
    )

    # GST (overrides HSN rate if set)
    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        help_text="GST rate % — overrides HSN code rate if set",
    )

    # Regulatory
    schedule_type = models.CharField(
        max_length=10,
        choices=ScheduleType.choices,
        default=ScheduleType.GENERAL,
    )

    # Optional descriptive unit & pack labels (for display/printing only; no stock math)
    unit_label = models.CharField(
        max_length=30,
        blank=True,
        default="",
        help_text="Optional unit label for bills & stock (e.g., Strip, Tablet, Bottle, Box)",
    )
    pack_display = models.CharField(
        max_length=30,
        blank=True,
        help_text="PACK column display on invoice, e.g. \"10's\" or \"100ml\"",
    )

    # Composite item flag
    is_composite = models.BooleanField(
        default=False,
        help_text="If checked, this item is a pack/bundle built from standard items.",
    )

    # Stock alert (applies to standard items)
    min_stock_level = models.PositiveIntegerField(
        default=0,
        help_text="Low-stock alert threshold",
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Product"
        verbose_name_plural = "Products"
        indexes = [
            models.Index(fields=["tenant", "name"]),
            models.Index(fields=["tenant", "short_code"]),
            models.Index(fields=["tenant", "manufacturer"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "short_code"],
                condition=~models.Q(short_code=""),
                name="unique_product_short_code_per_tenant",
            )
        ]

    def __str__(self):
        return f"{self.name} [{self.manufacturer.short_code}]"

    @property
    def effective_gst_rate(self):
        """Return the required product GST rate, including an explicit zero rate."""
        return self.gst_rate

    @property
    def display_unit(self) -> str:
        return self.unit_label or "Unit"


class ProductComponent(TenantModel):
    """
    One component line of a composite Product.
    Example: Paracetamol 650 Box (parent) -> 10 x Paracetamol 650 Strip (component).
    """

    parent = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="components",
    )
    component = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="used_in_composites",
    )
    quantity = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        help_text="Number of component units in 1 unit of the composite item",
    )

    class Meta:
        verbose_name = "Product Component"
        verbose_name_plural = "Product Components"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "parent", "component"],
                name="unique_component_per_composite",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0),
                name="positive_component_quantity",
            ),
        ]

    def __str__(self):
        return f"{self.parent.name} → {self.quantity} × {self.component.name}"

    def clean(self):
        super().clean()
        if self.parent_id and self.component_id:
            if self.parent_id == self.component_id:
                raise ValidationError("A product cannot be a component of itself.")
            if self.parent.tenant_id != self.component.tenant_id:
                raise ValidationError("Component must belong to the same organization.")
            if not self.parent.is_composite:
                raise ValidationError("Components can only be attached to a composite product.")
            if self.component.is_composite:
                raise ValidationError("A composite product cannot contain another composite product.")
