import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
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
from nsuite_core.context import clear_tenant_context, set_current_tenant
from pypdf import PdfReader

from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry

from .models import PurchaseItem, PurchaseReturn
from .return_service import PurchaseReturnLine, post_purchase_return
from .services import receive_purchase
from .tests import purchase_fixtures


class PurchaseReturnTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, _, self.line = purchase_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = receive_purchase(
            supplier_id=self.supplier.pk, bill_date=date(2026, 11, 28),
            supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[self.line],
        )
        self.item = PurchaseItem.objects.get()
        self.data = {
            "submission_key": uuid4(), "invoice_id": self.invoice.pk,
            "return_date": date(2026, 11, 29), "reason": "EXPIRY", "notes": "",
            "lines": [PurchaseReturnLine(self.item.pk, 3, 0)],
        }

    def tearDown(self):
        clear_tenant_context()

    def test_partial_and_full_return_post_stock_and_supplier_debit(self):
        first = post_purchase_return(**self.data)
        self.assertEqual((first.debit_note_number, first.net_amount), ("DN-2026-27-0001", Decimal("151.20")))
        second = post_purchase_return(**{
            **self.data, "submission_key": uuid4(), "lines": [PurchaseReturnLine(self.item.pk, 7, 1)],
        })
        self.assertEqual(first.net_amount + second.net_amount, self.invoice.net_amount)
        self.assertEqual(Batch.objects.get().current_qty, 0)
        self.assertEqual(list(StockMovement.objects.values_list("qty_change", flat=True)), [110, -30, -80])
        self.assertEqual(PartyLedgerEntry.objects.last().running_balance, Decimal("0"))

    def test_excess_return_and_replay_are_rejected(self):
        post_purchase_return(**self.data)
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            post_purchase_return(**self.data)
        with self.assertRaises(ValidationError):
            post_purchase_return(**{
                **self.data, "submission_key": uuid4(), "lines": [PurchaseReturnLine(self.item.pk, 8, 0)],
            })
        self.assertEqual(Batch.objects.get().current_qty, 80)
        self.assertEqual(PurchaseReturn.objects.count(), 1)

    def test_insufficient_stock_rolls_back(self):
        batch = Batch.objects.get()
        batch.current_qty = 20
        batch.save()
        with self.assertRaisesMessage(ValidationError, "Insufficient stock"):
            post_purchase_return(**self.data)
        self.assertFalse(PurchaseReturn.objects.exists())
        self.assertEqual(PartyLedgerEntry.objects.count(), 1)


class PurchaseReturnViewsTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, _, line = purchase_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = receive_purchase(
            supplier_id=self.supplier.pk, bill_date=date(2026, 11, 28),
            supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.item = PurchaseItem.objects.get()
        self.batch = Batch.objects.get()
        clear_tenant_context()
        self.user = get_user_model().objects.create_user(username="billing", tenant=self.tenant, role="BILLING")
        self.reader = get_user_model().objects.create_user(username="reader", tenant=self.tenant, role="READONLY")
        self.data = {
            "submission_key": str(uuid4()), "return_date": "2026-11-29", "reason": "EXPIRY", "notes": "",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1", "lines-MAX_NUM_FORMS": "100",
            "lines-0-item": str(self.item.pk), "lines-0-quantity": "3", "lines-0-free_quantity": "0",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_return_and_expiry_purchase_picker(self):
        self.client.force_login(self.user)
        choices = self.client.get(reverse("expiry_return_choices", args=[self.batch.pk]))
        self.assertContains(choices, self.invoice.bill_number)
        url = reverse("purchase_return_create", args=[self.invoice.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, self.data)
        note = PurchaseReturn.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_return_detail", args=[note.pk]))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 80)

    def test_readonly_and_cross_tenant_are_rejected(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("purchase_return_create", args=[self.invoice.pk]), self.data).status_code, 403)
        other, _, _, _ = purchase_fixtures()
        other_user = get_user_model().objects.create_user(username="other", tenant=other, role="BILLING")
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse("purchase_return_create", args=[self.invoice.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("expiry_return_choices", args=[self.batch.pk])).status_code, 404)
        self.assertFalse(PurchaseReturn.unscoped_objects.exists())

    def test_blank_extra_return_rows_are_ignored(self):
        self.client.force_login(self.user)
        data = {**self.data, "lines-TOTAL_FORMS": "3"}
        for index in (1, 2):
            data.update({
                f"lines-{index}-item": "", f"lines-{index}-quantity": "0",
                f"lines-{index}-free_quantity": "0",
            })
        response = self.client.post(reverse("purchase_return_create", args=[self.invoice.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PurchaseReturn.unscoped_objects.count(), 1)

    @skipUnless(
        os.environ.get("NSUITE_TEST_PDF") == "1"
        or (
            sys.platform == "win32"
            and (Path(sys.prefix) / "Tools" / "weasyprint" / "onedir" / "weasyprint" / "_internal").is_dir()
        ),
        "Local standalone WeasyPrint DLLs are not installed.",
    )
    def test_debit_note_pdf_preserves_supplier_snapshot(self):
        self.client.force_login(self.user)
        self.client.post(reverse("purchase_return_create", args=[self.invoice.pk]), self.data)
        note = PurchaseReturn.unscoped_objects.get()
        self.supplier.name = "Changed"
        self.supplier.save()
        response = self.client.get(reverse("purchase_return_pdf", args=[note.pk]))
        self.assertEqual(response.status_code, 200)
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
        for expected in ("DEBIT NOTE", "Supplier", "Medicine", "151.20", "Authorised Signatory"):
            self.assertIn(expected, text)
        self.assertNotIn("Changed", text)


@skipUnlessDBFeature("has_select_for_update")
class PurchaseReturnConcurrencyTests(TransactionTestCase):
    def test_parallel_returns_cannot_overdraw_batch(self):
        tenant, supplier, _, line = purchase_fixtures()
        set_current_tenant(str(tenant.pk))
        try:
            invoice = receive_purchase(
                supplier_id=supplier.pk, bill_date=date(2026, 11, 28),
                supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
                invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
            )
            item = PurchaseItem.objects.get()
        finally:
            clear_tenant_context()
        barrier = Barrier(2)

        def return_item():
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                try:
                    post_purchase_return(
                        submission_key=uuid4(), invoice_id=invoice.pk, return_date=date(2026, 11, 29),
                        reason="EXPIRY", notes="", lines=[PurchaseReturnLine(item.pk, 7, 0)],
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
        self.assertEqual(Batch.unscoped_objects.get().current_qty, 40)
