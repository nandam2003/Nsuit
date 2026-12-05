"""
nmed.catalog – Manufacturer, HSN Code, Product.

Products have a 3-level unit hierarchy:
  outer_pack (Box) → middle_pack (Strip/Sheet) → base_unit (Tablet/Capsule/ml)

Stock is tracked and billed in any of these three units.
Conversion factors define how many strips per box and units per strip.
"""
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

    Unit Hierarchy (approved):
      outer_pack_label  → Box / Carton (e.g., "Box of 10 strips")
      strips_per_box    → 10 (strips/sheets in one box)
      middle_pack_label → Strip / Sheet / Blister (e.g., "Strip of 10")
      units_per_strip   → 10 (tablets/capsules per strip)
      base_unit_label   → Tablet / Capsule / ml / g

    Stock in Batch is stored in BASE UNITS (smallest unit).
    When billing, the operator selects the billing_unit; the system converts to base units.

    Example: "Paracetamol 500mg Strip"
      outer_pack_label = "Box"      strips_per_box = 10
      middle_pack_label = "Strip"   units_per_strip = 10
      base_unit_label = "Tablet"
      → 1 Box = 100 Tablets; 1 Strip = 10 Tablets
    """

    class ScheduleType(models.TextChoices):
        GENERAL = "GENERAL", "General"
        H = "H", "Schedule H"
        H1 = "H1", "Schedule H1"
        X = "X", "Schedule X (Narcotic)"

    # Identity
    name = models.CharField(max_length=200, db_index=True)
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

    # Unit hierarchy
    base_unit_label = models.CharField(
        max_length=30,
        default="Tablet",
        help_text="Smallest unit: Tablet, Capsule, ml, g",
    )
    units_per_strip = models.PositiveIntegerField(
        default=10,
        validators=[MinValueValidator(1)],
        help_text="How many base units (tablets) in one strip/sheet",
    )
    middle_pack_label = models.CharField(
        max_length=30,
        default="Strip",
        help_text="Middle packaging: Strip, Sheet, Blister, Vial",
    )
    strips_per_box = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        help_text="How many strips in one outer box. Set 1 if product has no outer box.",
    )
    outer_pack_label = models.CharField(
        max_length=30,
        default="Box",
        help_text="Outer packaging label: Box, Carton, Bottle",
    )

    # For the bill PACK column (descriptive display only, e.g., "10's", "1×10", "100ml")
    pack_display = models.CharField(
        max_length=30,
        blank=True,
        help_text="PACK column display on invoice, e.g. \"10's\" or \"1x10x10\"",
    )

    # Stock alert
    min_stock_level = models.PositiveIntegerField(
        default=0,
        help_text="Low-stock alert threshold (in base units)",
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Product"
        verbose_name_plural = "Products"
        indexes = [
            models.Index(fields=["tenant", "name"]),
            models.Index(fields=["tenant", "manufacturer"]),
        ]

    def __str__(self):
        return f"{self.name} [{self.manufacturer.short_code}]"

    @property
    def effective_gst_rate(self):
        """Return the required product GST rate, including an explicit zero rate."""
        return self.gst_rate

    def units_in_box(self) -> int:
        """Total base units in one outer box."""
        return self.strips_per_box * self.units_per_strip

    def unit_label(self, unit: str) -> str:
        from .units import product_unit_label

        return product_unit_label(self, unit, fallback=self.base_unit_label)

    def to_base_units(self, qty: int, unit: str) -> int:
        """
        Convert a billed quantity to base units.

        unit options: 'BOX', 'STRIP', 'UNIT'
        """
        if unit == "BOX":
            return qty * self.units_in_box()
        if unit == "STRIP":
            return qty * self.units_per_strip
        return qty  # already in base units

    def from_base_units(self, base_qty: int, unit: str) -> tuple[int, int]:
        """
        Convert base units back to (qty, remainder) in given unit.
        Returns (qty_in_unit, leftover_base_units).
        """
        if unit == "BOX":
            per = self.units_in_box()
        elif unit == "STRIP":
            per = self.units_per_strip
        else:
            per = 1
        return base_qty // per, base_qty % per
