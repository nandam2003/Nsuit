"""
nmed.parties – Manufacturers, Suppliers, Medical Shops, Doctors.

A single Party model covers all external entities with a party_type discriminator.
This avoids duplicating address/contact fields across multiple models.
"""
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from nsuite_core.models import TenantModel


class Party(TenantModel):
    """
    Unified model for all external parties:
      - MEDICAL_SHOP : retail pharmacy buying from us (customer)
      - DOCTOR       : doctor / clinic buying from us (customer)
      - SUPPLIER     : manufacturer / stockist we buy from
      - BOTH         : acts as both supplier and customer
    """

    class PartyType(models.TextChoices):
        MEDICAL_SHOP = "MEDICAL_SHOP", "Medical Shop"
        DOCTOR = "DOCTOR", "Doctor / Clinic"
        SUPPLIER = "SUPPLIER", "Manufacturer / Stockist"
        BOTH = "BOTH", "Supplier & Customer"

    # Basic identity
    name = models.CharField(max_length=200, db_index=True)
    party_type = models.CharField(max_length=20, choices=PartyType.choices, db_index=True)
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    state_code = models.CharField(
        max_length=2,
        blank=True,
        help_text="2-digit GST state code — used to determine CGST/SGST vs IGST",
    )
    pincode = models.CharField(max_length=6, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)

    # Regulatory
    gstin = models.CharField(max_length=15, blank=True, help_text="15-character GSTIN")
    dl_no_20b = models.CharField(max_length=100, blank=True, help_text="Drug License 20B")
    dl_no_21b = models.CharField(max_length=100, blank=True, help_text="Drug License 21B")
    medical_reg_no = models.CharField(
        max_length=50,
        blank=True,
        help_text="Medical Council registration number (Doctors only)",
    )
    pan_no = models.CharField(max_length=10, blank=True)
    aadhaar_no = models.CharField(max_length=12, blank=True)

    # Credit terms (for customer parties)
    credit_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0"),
        validators=[MinValueValidator(Decimal("0"))],
    )
    credit_period_days = models.PositiveIntegerField(
        default=30,
        help_text="Credit period in days — used for ageing report",
    )

    # Opening balance (DR = they owe us; CR = we owe them)
    opening_balance = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0"),
        help_text="Positive = party owes us (DR); Negative = we owe party (CR)",
    )
    opening_balance_date = models.DateField(null=True, blank=True)

    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        verbose_name = "Party"
        verbose_name_plural = "Parties"
        indexes = [
            models.Index(fields=["tenant", "party_type", "is_active"]),
            models.Index(fields=["tenant", "name"]),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_party_type_display()})"

    @property
    def is_customer(self) -> bool:
        return self.party_type in (self.PartyType.MEDICAL_SHOP, self.PartyType.DOCTOR, self.PartyType.BOTH)

    @property
    def is_supplier(self) -> bool:
        return self.party_type in (self.PartyType.SUPPLIER, self.PartyType.BOTH)

    @property
    def is_gst_registered(self) -> bool:
        return bool(self.gstin and len(self.gstin) == 15)
