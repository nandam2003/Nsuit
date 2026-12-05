from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from django_q.models import Schedule
from nsuite_core.context import clear_tenant_context, get_current_tenant_id, set_current_tenant

from nmed.billing.test_services import sale_fixtures
from nmed.inventory.models import Batch

from .expiry_scanner import scan_all_agencies
from .models import ExpiryScan


class ExpiryScannerTests(TestCase):
    def tearDown(self):
        clear_tenant_context()

    def test_scans_every_tenant_idempotently_and_restores_context(self):
        tenant, _, product, batch, _ = sale_fixtures()
        other, _, _, other_batch, _ = sale_fixtures()
        today = timezone.localdate()
        batch.expiry_date = today - timedelta(days=1)
        batch.save()
        other_batch.expiry_date = today + timedelta(days=10)
        other_batch.save()
        product.min_stock_level = 5
        product.save()
        set_current_tenant("previous-context")
        scan_all_agencies()
        scan_all_agencies()
        self.assertEqual(get_current_tenant_id(), "previous-context")
        self.assertEqual(ExpiryScan.unscoped_objects.count(), 2)
        first = ExpiryScan.unscoped_objects.get(tenant=tenant)
        second = ExpiryScan.unscoped_objects.get(tenant=other)
        self.assertEqual((first.expired_count, first.low_stock_count), (1, 1))
        self.assertEqual((second.expired_count, second.critical_count), (0, 1))
        Batch.unscoped_objects.create(
            tenant=tenant, product=product, batch_number="new", expiry_date=today + timedelta(days=5),
            mrp=Decimal("10"), purchase_rate=Decimal("1"), sale_rate=Decimal("2"), current_qty=1,
        )
        scan_all_agencies()
        first.refresh_from_db()
        self.assertEqual(first.critical_count, 1)

    def test_schedule_command_is_idempotent_and_runs_at_six(self):
        call_command("schedule_expiry_scan", stdout=StringIO())
        call_command("schedule_expiry_scan", stdout=StringIO())
        schedule = Schedule.objects.get(name="nmed-daily-expiry-scan")
        self.assertEqual(Schedule.objects.filter(name="nmed-daily-expiry-scan").count(), 1)
        self.assertEqual(schedule.schedule_type, Schedule.DAILY)
        self.assertEqual(timezone.localtime(schedule.next_run).hour, 6)
