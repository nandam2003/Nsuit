from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.purchasing.models import PurchaseItem
from nmed.purchasing.return_service import PurchaseReturnLine, post_purchase_return
from nmed.purchasing.services import receive_purchase
from nmed.purchasing.tests import purchase_fixtures

from .models import PartyLedgerEntry, PaymentVoucher, PurchasePaymentAllocation
from .services import InvoiceAllocation, post_voucher


class PurchaseAllocationTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, _, line = purchase_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = receive_purchase(
            supplier_id=self.supplier.pk, bill_date=date(2026, 11, 28),
            supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.data = {
            "submission_key": uuid4(), "party_id": self.supplier.pk, "voucher_type": "PAYMENT",
            "voucher_date": date(2026, 11, 29), "amount": Decimal("200"), "payment_mode": "CASH",
            "purchase_allocations": (InvoiceAllocation(self.invoice.pk, Decimal("200")),),
        }

    def tearDown(self):
        clear_tenant_context()

    def test_partial_and_full_supplier_settlement(self):
        post_voucher(**self.data)
        post_voucher(**{
            **self.data, "submission_key": uuid4(), "amount": Decimal("304"),
            "purchase_allocations": (InvoiceAllocation(self.invoice.pk, Decimal("304")),),
        })
        self.assertEqual(list(PurchasePaymentAllocation.objects.values_list("amount", flat=True)),
                         [Decimal("200"), Decimal("304")])
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("-504"), Decimal("-304"), Decimal("0")])
        allocation = PurchasePaymentAllocation.objects.first()
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                PurchasePaymentAllocation.objects.filter(pk=allocation.pk).update(amount=Decimal("1"))

    def test_return_and_existing_payment_reduce_available_allocation(self):
        item = PurchaseItem.objects.get(invoice=self.invoice)
        post_purchase_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="", lines=[PurchaseReturnLine(item.pk, 3, 0)],
        )
        with self.assertRaises(ValidationError):
            post_voucher(**{
                **self.data, "amount": Decimal("353"),
                "purchase_allocations": (InvoiceAllocation(self.invoice.pk, Decimal("353")),),
            })
        self.assertFalse(PaymentVoucher.objects.exists())

    def test_supplier_payment_ui_and_ageing(self):
        clear_tenant_context()
        user = get_user_model().objects.create_user(username="accountant", tenant=self.tenant, role="ACCOUNTANT")
        self.client.force_login(user)
        response = self.client.post(reverse("voucher_create"), {
            "submission_key": str(uuid4()), "party": str(self.supplier.pk), "voucher_type": "PAYMENT",
            "voucher_date": "2026-11-29", "amount": "200", "payment_mode": "CASH",
            "purchase_invoice": str(self.invoice.pk), "purchase_allocation_amount": "200",
        })
        self.assertRedirects(response, reverse("voucher_list"))
        with patch("nmed.ledger.views.timezone.localdate", return_value=date(2027, 1, 1)):
            report = self.client.get(reverse("outstanding"))
        self.assertEqual(report.context["purchase_ageing"][0][1], Decimal("304"))
        self.assertContains(report, "31-60")

    def test_outstanding_surfaces_unlinked_expiry_debit_notes(self):
        from datetime import timedelta

        from nmed.inventory.models import Batch
        from nmed.purchasing.return_service import post_unlinked_expiry_return

        batch = Batch.objects.get()
        batch.expiry_date = date(2026, 11, 20)
        batch.save()
        note = post_unlinked_expiry_return(
            submission_key=uuid4(), supplier_id=self.supplier.pk, batch_id=batch.pk,
            return_date=date(2026, 11, 29), invoice_type="TAX_INVOICE", quantity=2,
            rate=Decimal("50"), discount_pct=Decimal("0"), gst_rate=Decimal("12"),
            notes="Expired stock",
        )
        clear_tenant_context()
        user = get_user_model().objects.create_user(username="acc-unlinked", tenant=self.tenant, role="ACCOUNTANT")
        self.client.force_login(user)
        with patch("nmed.ledger.views.timezone.localdate", return_value=date(2026, 11, 30) + timedelta(days=1)):
            report = self.client.get(reverse("outstanding"))
        self.assertEqual(report.context["unlinked_purchase_returns"], [note])
        self.assertEqual(report.context["unlinked_purchase_return_total"], Decimal("112.00"))
        self.assertContains(report, "Unlinked Expiry Debit Notes")
        self.assertContains(report, note.debit_note_number)
        self.assertContains(report, "112.00")

    def test_voucher_create_prefills_purchase_invoice_from_query_param(self):
        clear_tenant_context()
        user = get_user_model().objects.create_user(username="acc-prefill", tenant=self.tenant, role="ACCOUNTANT")
        self.client.force_login(user)
        response = self.client.get(f"{reverse('voucher_create')}?purchase_invoice={self.invoice.pk}")
        initial = response.context["form"].initial
        self.assertEqual(initial["voucher_type"], "PAYMENT")
        self.assertEqual(initial["party"], str(self.supplier.pk))
        self.assertEqual(initial["purchase_invoice"], str(self.invoice.pk))


@skipUnlessDBFeature("has_select_for_update")
class PurchaseAllocationConcurrencyTests(TransactionTestCase):
    def test_parallel_supplier_payments_cannot_overallocate(self):
        tenant, supplier, _, line = purchase_fixtures()
        set_current_tenant(str(tenant.pk))
        try:
            invoice = receive_purchase(
                supplier_id=supplier.pk, bill_date=date(2026, 11, 28),
                supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
                invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
            )
        finally:
            clear_tenant_context()
        barrier = Barrier(2)

        def pay():
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                try:
                    post_voucher(
                        submission_key=uuid4(), party_id=supplier.pk, voucher_type="PAYMENT",
                        voucher_date=date(2026, 11, 29), amount=Decimal("400"), payment_mode="CASH",
                        purchase_allocations=(InvoiceAllocation(invoice.pk, Decimal("400")),),
                    )
                    return "posted"
                except ValidationError:
                    return "rejected"
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: pay(), range(2)))
        self.assertCountEqual(results, ["posted", "rejected"])
        self.assertEqual(PurchasePaymentAllocation.unscoped_objects.count(), 1)
