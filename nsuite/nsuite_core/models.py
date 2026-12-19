"""
nsuite_core.models – Platform-level abstract models and custom User.

TenantModel  → abstract base inherited by every NMed business model.
User         → custom user extending AbstractUser with tenant FK and role.
"""
import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q, UniqueConstraint
from django.db.models.functions import Lower

from .context import get_current_tenant_id

# ---------------------------------------------------------------------------
# Tenant-scoped Manager
# ---------------------------------------------------------------------------

class TenantManager(models.Manager):
    """
    Default manager for all TenantModel subclasses.
    Automatically scopes queries to the current request's tenant.
    Raises RuntimeError if no tenant context is set (prevents data leaks).
    """

    def get_queryset(self):
        tenant_id = get_current_tenant_id()
        if tenant_id is None:
            raise RuntimeError(
                "Tenant context is not set. "
                "Use TenantModel.unscoped_objects for superadmin/background tasks."
            )
        return super().get_queryset().filter(tenant_id=tenant_id)


# ---------------------------------------------------------------------------
# Abstract Tenant Base Model
# ---------------------------------------------------------------------------

class TenantModel(models.Model):
    """
    Abstract base for all business entities in NSuit.

    Every NMed model inherits this to get:
      - UUID primary key
      - tenant FK (row-level isolation)
      - created_at / updated_at audit timestamps
      - Scoped `objects` manager (auto-filters by tenant)
      - Unscoped `unscoped_objects` manager (superadmin/background jobs only)
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        db_index=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TenantManager()
    unscoped_objects = models.Manager()  # Use only in background jobs / admin

    class Meta:
        abstract = True


# ---------------------------------------------------------------------------
# Custom User Model
# ---------------------------------------------------------------------------

class User(AbstractUser):
    """
    NSuit User. Extends Django's AbstractUser with:
      - tenant FK (which agency this user belongs to)
      - role (determines what they can do)
    """

    class Role(models.TextChoices):
        ADMIN = "ADMIN", "Admin"
        BILLING = "BILLING", "Billing Operator"
        ACCOUNTANT = "ACCOUNTANT", "Accountant"
        READONLY = "READONLY", "View Only"

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users",
    )
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.BILLING,
    )

    class Meta:
        verbose_name = "User"
        verbose_name_plural = "Users"
        constraints = [
            UniqueConstraint(
                Lower("email"),
                condition=~Q(email=""),
                name="unique_user_email_ci",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"

    @property
    def is_admin(self) -> bool:
        return self.role == self.Role.ADMIN or self.is_superuser

    @property
    def can_post_invoices(self) -> bool:
        return self.role in (self.Role.ADMIN, self.Role.BILLING)

    @property
    def can_manage_payments(self) -> bool:
        return self.role in (self.Role.ADMIN, self.Role.ACCOUNTANT)
