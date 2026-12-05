from django.utils import timezone
from nsuite_core.context import get_current_tenant_id, set_current_tenant

from nmed.inventory.alerts import expiry_counts
from nmed.tenants.models import Tenant

from .models import ExpiryScan


def scan_all_agencies():
    """Persist one daily count snapshot per agency; dashboard counts remain live."""
    previous_tenant = get_current_tenant_id()
    today = timezone.localdate()
    try:
        for tenant in Tenant.objects.iterator():
            set_current_tenant(str(tenant.pk))
            counts = expiry_counts(tenant, today)
            ExpiryScan.objects.update_or_create(
                tenant=tenant, scan_date=today,
                defaults={
                    "expired_count": counts.expired, "critical_count": counts.critical,
                    "short_count": counts.short, "low_stock_count": counts.low_stock,
                },
            )
    finally:
        set_current_tenant(previous_tenant)
