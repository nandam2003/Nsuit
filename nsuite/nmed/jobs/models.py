from django.db import models
from nsuite_core.models import TenantModel


class ExpiryScan(TenantModel):
    scan_date = models.DateField()
    expired_count = models.PositiveIntegerField(default=0)
    critical_count = models.PositiveIntegerField(default=0)
    short_count = models.PositiveIntegerField(default=0)
    low_stock_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "scan_date"], name="unique_daily_expiry_scan"),
        ]
