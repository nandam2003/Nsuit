from dataclasses import dataclass
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db.models import F, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id

from nmed.catalog.models import Product

from .models import Batch


@dataclass(frozen=True)
class ExpiryCounts:
    expired: int
    critical: int
    short: int
    low_stock: int


def expiry_counts(tenant, today: date | None = None) -> ExpiryCounts:
    if str(tenant.pk) != str(get_current_tenant_id()):
        raise ValidationError("Agency does not match the current tenant context.")
    today = today or timezone.localdate()
    batches = Batch.objects.filter(current_qty__gt=0, quarantine=False)
    critical = today + timedelta(days=tenant.critical_expiry_days)
    short = today + timedelta(days=tenant.short_expiry_days)
    low = Product.objects.filter(is_active=True, is_composite=False, min_stock_level__gt=0).annotate(
        sellable_qty=Coalesce(
            Sum(
                "batches__current_qty",
                filter=Q(
                    batches__tenant_id=tenant.pk, batches__quarantine=False, batches__expiry_date__gte=today,
                ),
            ),
            0,
        )
    ).filter(sellable_qty__lt=F("min_stock_level")).count()
    return ExpiryCounts(
        expired=batches.filter(expiry_date__lt=today).count(),
        critical=batches.filter(expiry_date__gte=today, expiry_date__lte=critical).count(),
        short=batches.filter(expiry_date__gt=critical, expiry_date__lte=short).count(),
        low_stock=low,
    )
