import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from nsuite_core.context import clear_tenant_context, set_current_tenant
from pypdf import PdfReader

from nmed.inventory.models import QuarantinedStock, StockMovement
from nmed.inventory.services import release_quarantined_stock
from nmed.ledger.models import PartyLedgerEntry
from nmed.ledger.services import InvoiceAllocation, post_voucher

from .models import SalesItem, SalesReturn
from .return_service import ReturnLine, post_sales_return
from .services import post_sale
from .test_services import sale_fixtures


class SalesReturnTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, self.batch, line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.item = SalesItem.objects.get()
        self.data = {
            "submission_key": uuid4(), "invoice_id": self.invoice.pk,
            "return_date": date(2026, 11, 29), "reason": "Returned",
            "lines": [ReturnLine(self.item.pk, 3, 0, False)],
        }

    def tearDown(self):
        clear_tenant_context()

    def test_partial_then_quarantined_return_and_release(self):
        first = post_sales_return(**self.data)
        self.assertEqual((first.credit_note_number, first.net_amount), ("CN-2026-27-0001", Decimal("151.20")))
        second = post_sales_return(**{
            **self.data, "submission_key": uuid4(), "lines": [ReturnLine(self.item.pk, 7, 1, True)],
        })
        self.assertEqual(first.net_amount + second.net_amount, self.invoice.net_amount)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 420)
        held = QuarantinedStock.objects.get()
        self.assertEqual(held.quantity, 80)
        self.assertEqual(PartyLedgerEntry.objects.last().running_balance, Decimal("0"))
        release_quarantined_stock(held.pk)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 500)
        self.assertEqual(list(StockMovement.objects.values_list("qty_change", flat=True)), [-110, 30, 0, 80])
        with self.assertRaises(ValidationError):
            release_quarantined_stock(held.pk)

    def test_reject_excess_or_duplicate_return_without_side_effects(self):
        post_sales_return(**self.data)
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            post_sales_return(**self.data)
        with self.assertRaises(ValidationError):
            post_sales_return(**{
                **self.data, "submission_key": uuid4(), "lines": [ReturnLine(self.item.pk, 8, 0, False)],
            })
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 420)
        self.assertEqual(SalesReturn.objects.count(), 1)

    def test_expired_return_requires_quarantine_and_cannot_release(self):
        self.batch.expiry_date = timezone.localdate() - timedelta(days=1)
        self.batch.save()
        with self.assertRaises(ValidationError):
            post_sales_return(**self.data)
        post_sales_return(**{**self.data, "lines": [ReturnLine(self.item.pk, 3, 0, True)]})
        with self.assertRaises(ValidationError):
            release_quarantined_stock(QuarantinedStock.objects.get().pk)

    def test_credit_note_reduces_invoice_available_for_receipt_allocation(self):
        post_sales_return(**self.data)
        with self.assertRaises(ValidationError):
            post_voucher(
                submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
                voucher_date=date(2026, 11, 30), amount=Decimal("353"), payment_mode="CASH",
                allocations=(InvoiceAllocation(self.invoice.pk, Decimal("353")),),
            )
        self.assertEqual(PartyLedgerEntry.objects.count(), 2)


class SalesReturnViewsTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, self.batch, line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.item = SalesItem.objects.get()
        clear_tenant_context()
        self.billing = get_user_model().objects.create_user(username="billing", tenant=self.tenant, role="BILLING")
        self.admin = get_user_model().objects.create_user(username="admin", tenant=self.tenant, role="ADMIN")
        self.data = {
            "submission_key": str(uuid4()), "return_date": "2026-11-29", "reason": "Inspection",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1", "lines-MAX_NUM_FORMS": "100",
            "lines-0-item": str(self.item.pk), "lines-0-quantity": "3",
            "lines-0-free_quantity": "1", "lines-0-quarantine": "on",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_return_and_admin_quarantine_release(self):
        self.client.force_login(self.billing)
        url = reverse("sales_return_create", args=[self.invoice.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, self.data)
        note = SalesReturn.unscoped_objects.get()
        self.assertRedirects(response, reverse("sales_return_detail", args=[note.pk]))
        held = QuarantinedStock.unscoped_objects.get()
        self.assertEqual(held.quantity, 40)
        self.assertContains(self.client.get(reverse("quarantined_stock_list")), "Medicine")
        self.assertEqual(self.client.post(reverse("quarantine_release", args=[held.pk])).status_code, 403)
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(reverse("quarantine_release", args=[held.pk])), reverse("quarantined_stock_list"))
        held.refresh_from_db()
        self.assertIsNotNone(held.released_at)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 430)

    def test_cannot_return_other_agency_invoice(self):
        other, _, _, _, _ = sale_fixtures()
        user = get_user_model().objects.create_user(username="other", tenant=other, role="BILLING")
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("sales_return_create", args=[self.invoice.pk])).status_code, 404)

    def test_blank_extra_return_rows_are_ignored(self):
        self.client.force_login(self.billing)
        data = {**self.data, "lines-TOTAL_FORMS": "3"}
        for index in (1, 2):
            data.update({
                f"lines-{index}-item": "", f"lines-{index}-quantity": "0",
                f"lines-{index}-free_quantity": "0", f"lines-{index}-quarantine": "on",
            })
        response = self.client.post(reverse("sales_return_create", args=[self.invoice.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SalesReturn.unscoped_objects.count(), 1)

    @skipUnless(
        os.environ.get("NSUITE_TEST_PDF") == "1"
        or (
            sys.platform == "win32"
            and (Path(sys.prefix) / "Tools" / "weasyprint" / "onedir" / "weasyprint" / "_internal").is_dir()
        ),
        "Local standalone WeasyPrint DLLs are not installed.",
    )
    def test_credit_note_pdf_preserves_party_snapshot(self):
        self.client.force_login(self.billing)
        self.client.post(reverse("sales_return_create", args=[self.invoice.pk]), self.data)
        note = SalesReturn.unscoped_objects.get()
        self.customer.name = "Changed"
        self.customer.save()
        response = self.client.get(reverse("sales_return_pdf", args=[note.pk]))
        self.assertEqual(response.status_code, 200)
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
        for expected in ("Credit Note".upper(), "Customer", "Medicine", "151.20", "Authorised Signatory"):
            self.assertIn(expected, text)
        self.assertNotIn("Changed", text)


@skipUnlessDBFeature("has_select_for_update")
class ReturnConcurrencyTests(TransactionTestCase):
    def test_parallel_returns_cannot_exceed_original_quantity(self):
        tenant, customer, _, batch, line = sale_fixtures()
        set_current_tenant(str(tenant.pk))
        try:
            invoice = post_sale(
                submission_key=uuid4(), customer_id=customer.pk, bill_date=date(2026, 11, 28),
                invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
            )
            item = SalesItem.objects.get()
        finally:
            clear_tenant_context()
        barrier = Barrier(2)

        def return_item():
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                try:
                    post_sales_return(
                        submission_key=uuid4(), invoice_id=invoice.pk, return_date=date(2026, 11, 29),
                        reason="", lines=[ReturnLine(item.pk, 7, 0, False)],
                    )
                    return "posted"
                except ValidationError:
                    return "rejected"
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: return_item(), range(2)))
        self.assertCountEqual(results, ["posted", "rejected"])
        batch.refresh_from_db()
        self.assertEqual(batch.current_qty, 460)
