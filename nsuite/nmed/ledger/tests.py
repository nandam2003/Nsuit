from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.billing.models import SalesItem
from nmed.billing.return_service import ReturnLine, post_sales_return
from nmed.billing.services import post_sale
from nmed.billing.test_services import sale_fixtures

from .models import PartyLedgerEntry, PaymentAllocation, PaymentVoucher
from .services import InvoiceAllocation, post_voucher


class VoucherServiceTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, _, line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.data = {
            "submission_key": uuid4(),
            "party_id": self.customer.pk, "voucher_type": "RECEIPT", "voucher_date": date(2026, 11, 29),
            "amount": Decimal("200"), "payment_mode": "CASH",
            "allocations": (InvoiceAllocation(self.invoice.pk, Decimal("200")),),
        }

    def tearDown(self):
        clear_tenant_context()

    def test_partial_and_full_settlement(self):
        first = post_voucher(**self.data)
        self.assertEqual(first.voucher_number, "RCPT-2026-27-0001")
        self.assertEqual(first.settled_invoices.get().pk, self.invoice.pk)
        post_voucher(**{
            **self.data, "submission_key": uuid4(), "amount": Decimal("304"),
            "allocations": (InvoiceAllocation(self.invoice.pk, Decimal("304")),),
        })
        self.assertEqual(list(PaymentAllocation.objects.values_list("amount", flat=True)),
                         [Decimal("200"), Decimal("304")])
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("504"), Decimal("304"), Decimal("0")])

    def test_overallocation_rolls_back(self):
        post_voucher(**self.data)
        with self.assertRaises(ValidationError):
            post_voucher(**{
                **self.data, "submission_key": uuid4(), "amount": Decimal("305"),
                "allocations": (InvoiceAllocation(self.invoice.pk, Decimal("305")),),
            })
        self.assertEqual(PaymentVoucher.objects.count(), 1)
        self.assertEqual(PaymentAllocation.objects.count(), 1)

    def test_invalid_date_party_and_allocation_amount(self):
        for changes in (
            {"voucher_date": date(2026, 11, 27)},
            {"amount": Decimal("100")},
            {"voucher_type": "PAYMENT"},
            {"allocations": (InvoiceAllocation(self.invoice.pk, Decimal("-1")),)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                post_voucher(**{**self.data, **changes})
        self.assertFalse(PaymentVoucher.objects.exists())

    def test_unallocated_receipt_remains_party_credit(self):
        post_voucher(**{**self.data, "allocations": ()})
        self.assertFalse(PaymentAllocation.objects.exists())
        self.assertEqual(PartyLedgerEntry.objects.last().running_balance, Decimal("304"))

    def test_repeated_submission_does_not_duplicate_receipt(self):
        post_voucher(**self.data)
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            post_voucher(**self.data)
        self.assertEqual(PaymentVoucher.objects.count(), 1)
        self.assertEqual(PaymentAllocation.objects.count(), 1)

    def test_running_balance_respects_future_opening_balance_date(self):
        other, customer, _, _, line = sale_fixtures()
        customer.opening_balance = Decimal("50")
        customer.opening_balance_date = date(2026, 12, 1)
        customer.save()
        set_current_tenant(str(other.pk))
        post_sale(
            submission_key=uuid4(), customer_id=customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        post_voucher(
            submission_key=uuid4(), party_id=customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 29), amount=Decimal("100"), payment_mode="CASH",
        )
        post_voucher(
            submission_key=uuid4(), party_id=customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 12, 2), amount=Decimal("100"), payment_mode="CASH",
        )
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("504"), Decimal("404"), Decimal("354")])

    def test_customer_refund_after_paid_invoice_return(self):
        post_voucher(**{
            **self.data, "amount": Decimal("504"),
            "allocations": (InvoiceAllocation(self.invoice.pk, Decimal("504")),),
        })
        item = SalesItem.objects.get(invoice=self.invoice)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 30),
            reason="", lines=[ReturnLine(item.pk, 3, 0, False)],
        )
        refund = post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="REFUND",
            voucher_date=date(2026, 12, 1), amount=Decimal("151.20"), payment_mode="CASH",
        )
        self.assertEqual(refund.voucher_number, "RFND-2026-27-0001")
        self.assertEqual(PartyLedgerEntry.objects.last().running_balance, Decimal("0"))


class VoucherViewTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, _, line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        clear_tenant_context()
        self.accountant = get_user_model().objects.create_user(
            username="accountant", role="ACCOUNTANT", tenant=self.tenant
        )
        self.reader = get_user_model().objects.create_user(username="reader", role="READONLY", tenant=self.tenant)
        self.data = {
            "submission_key": str(uuid4()),
            "party": str(self.customer.pk), "voucher_type": "RECEIPT", "voucher_date": "2026-11-29",
            "amount": "200", "payment_mode": "CASH", "invoice": str(self.invoice.pk), "allocation_amount": "200",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_create_receipt_and_view_ageing(self):
        self.client.force_login(self.accountant)
        self.assertRedirects(self.client.post(reverse("voucher_create"), self.data), reverse("voucher_list"))
        with patch("nmed.ledger.views.timezone.localdate", return_value=date(2027, 1, 1)):
            response = self.client.get(reverse("outstanding"))
        self.assertContains(response, "304.00")
        self.assertContains(response, "31-60")
        self.assertEqual(PaymentAllocation.unscoped_objects.get().amount, Decimal("200"))

    def test_readonly_and_cross_tenant_invoices_are_rejected(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("voucher_create"), self.data).status_code, 403)
        self.assertEqual(self.client.get(reverse("outstanding")).status_code, 403)
        other, _, _, _, line = sale_fixtures()
        other_user = get_user_model().objects.create_user(username="other", tenant=other, role="ACCOUNTANT")
        self.client.force_login(other_user)
        response = self.client.post(reverse("voucher_create"), self.data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PaymentVoucher.unscoped_objects.exists())

    def test_outstanding_excludes_future_entries_and_includes_inactive_parties(self):
        self.client.force_login(self.accountant)
        response = self.client.post(reverse("voucher_create"), {**self.data, "voucher_date": "2026-12-01"})
        self.assertRedirects(response, reverse("voucher_list"))
        self.customer.is_active = False
        self.customer.opening_balance = Decimal("50")
        self.customer.opening_balance_date = date(2026, 12, 1)
        self.customer.save()
        with patch("nmed.ledger.views.timezone.localdate", return_value=date(2026, 11, 29)):
            report = self.client.get(reverse("outstanding"))
        self.assertEqual(report.context["party_balances"][0][1], Decimal("504"))
        self.assertEqual(report.context["ageing"][0][1], Decimal("504"))
        self.assertContains(report, "Customer")
        self.assertContains(report, "Inactive")
        with patch("nmed.ledger.views.timezone.localdate", return_value=date(2026, 12, 2)):
            report = self.client.get(reverse("outstanding"))
        self.assertEqual(report.context["party_balances"][0][1], Decimal("354"))
        self.assertEqual(report.context["ageing"][0][1], Decimal("304"))


@skipUnlessDBFeature("has_select_for_update")
class VoucherConcurrencyTests(TransactionTestCase):
    def test_parallel_allocations_do_not_oversettle(self):
        tenant, customer, _, _, line = sale_fixtures()
        set_current_tenant(str(tenant.pk))
        try:
            invoice = post_sale(
                submission_key=uuid4(), customer_id=customer.pk, bill_date=date(2026, 11, 28),
                invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
            )
        finally:
            clear_tenant_context()
        barrier = Barrier(2)

        def receive():
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                try:
                    post_voucher(
                        submission_key=uuid4(), party_id=customer.pk, voucher_type="RECEIPT", voucher_date=date(2026, 11, 29),
                        amount=Decimal("400"), payment_mode="CASH",
                        allocations=(InvoiceAllocation(invoice.pk, Decimal("400")),),
                    )
                    return "posted"
                except ValidationError:
                    return "rejected"
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: receive(), range(2)))
        self.assertCountEqual(results, ["posted", "rejected"])
        self.assertEqual(PaymentAllocation.unscoped_objects.count(), 1)
