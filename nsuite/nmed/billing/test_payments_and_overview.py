from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.ledger.models import PartyLedgerEntry, PaymentAllocation, PaymentVoucher
from nmed.ledger.services import InvoiceAllocation, post_voucher
from nmed.parties.models import Party

from .models import SalesInvoice, SalesItem
from .payment_status import annotate_sales_invoices, attach_payment_summary
from .return_service import ReturnLine, post_sales_return
from .services import post_sale
from .test_services import sale_fixtures


class SalesPaymentStatusAndOverviewTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, _, self.line = sale_fixtures()
        self.customer.credit_period_days = 10
        self.customer.credit_limit = Decimal("1000.00")
        self.customer.save()

        self.admin = get_user_model().objects.create_user(
            username="admin", role="ADMIN", tenant=self.tenant
        )
        self.accountant = get_user_model().objects.create_user(
            username="accountant", role="ACCOUNTANT", tenant=self.tenant
        )
        self.billing = get_user_model().objects.create_user(
            username="billing", role="BILLING", tenant=self.tenant
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", role="READONLY", tenant=self.tenant
        )

        set_current_tenant(str(self.tenant.pk))
        self.credit_inv = post_sale(
            submission_key=uuid4(),
            customer_id=self.customer.pk,
            bill_date=date(2026, 11, 1),
            invoice_type="TAX_INVOICE",
            payment_mode="CREDIT",
            lines=[self.line],
        )  # Net = 504.00
        self.cash_inv = post_sale(
            submission_key=uuid4(),
            customer_id=self.customer.pk,
            bill_date=date(2026, 11, 5),
            invoice_type="TAX_INVOICE",
            payment_mode="CASH",
            lines=[self.line],
        )  # Net = 504.00
        clear_tenant_context()

    def tearDown(self):
        clear_tenant_context()

    def test_derived_payment_status_lifecycle_and_multiple_allocations_returns(self):
        set_current_tenant(str(self.tenant.pk))
        # Credit starts DUE, Cash starts PAID
        credit = annotate_sales_invoices(SalesInvoice.objects.filter(pk=self.credit_inv.pk)).get()
        cash = annotate_sales_invoices(SalesInvoice.objects.filter(pk=self.cash_inv.pk)).get()
        s_due = attach_payment_summary(credit, today=date(2026, 11, 20))
        s_cash = attach_payment_summary(cash, today=date(2026, 11, 20))
        self.assertEqual((s_due.status, s_due.status_label, s_due.outstanding_amount), ("DUE", "Due", Decimal("504.00")))
        self.assertTrue(s_due.is_overdue)
        self.assertEqual(s_due.days_overdue, 9)
        self.assertEqual((s_cash.status, s_cash.paid_amount, s_cash.outstanding_amount), ("PAID", Decimal("504.00"), Decimal("0.00")))

        # Two partial payments + two partial returns must NOT multiply in SQL annotations
        post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 2), amount=Decimal("100.00"), payment_mode="CASH",
            allocations=(InvoiceAllocation(self.credit_inv.pk, Decimal("100.00")),),
        )
        post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 3), amount=Decimal("50.00"), payment_mode="UPI",
            allocations=(InvoiceAllocation(self.credit_inv.pk, Decimal("50.00")),),
        )
        item = SalesItem.objects.get(invoice=self.credit_inv)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.credit_inv.pk,
            return_date=date(2026, 11, 4), reason="", lines=[ReturnLine(item.pk, 1, 0, False)],
        )
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.credit_inv.pk,
            return_date=date(2026, 11, 5), reason="", lines=[ReturnLine(item.pk, 1, 0, False)],
        )
        credit = annotate_sales_invoices(SalesInvoice.objects.filter(pk=self.credit_inv.pk)).get()
        summary = attach_payment_summary(credit, today=date(2026, 11, 20))
        self.assertEqual(summary.paid_amount, Decimal("150.00"))
        self.assertEqual(summary.returned_amount, Decimal("100.80"))
        self.assertEqual(summary.outstanding_amount, Decimal("253.20"))
        self.assertEqual(summary.status, "PARTIAL")
        self.assertEqual(summary.status_label, "Partially Paid")

        # Settle remaining amount -> PAID
        post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 6), amount=Decimal("253.20"), payment_mode="NEFT",
            allocations=(InvoiceAllocation(self.credit_inv.pk, Decimal("253.20")),),
        )
        credit = annotate_sales_invoices(SalesInvoice.objects.filter(pk=self.credit_inv.pk)).get()
        summary = attach_payment_summary(credit, today=date(2026, 11, 20))
        self.assertEqual(summary.status, "PAID")
        self.assertEqual(summary.outstanding_amount, Decimal("0.00"))
        self.assertFalse(summary.is_overdue)

    def test_sales_list_shows_status_filters_and_role_gated_pay_action(self):
        self.client.force_login(self.accountant)
        with patch("nmed.billing.views.timezone.localdate", return_value=date(2026, 11, 5)):
            resp = self.client.get(reverse("sales_list"))
        self.assertEqual(resp.context["summary_total_billed"], Decimal("1008.00"))
        self.assertEqual(resp.context["summary_total_paid"], Decimal("504.00"))
        self.assertEqual(resp.context["summary_total_due"], Decimal("504.00"))
        self.assertContains(resp, "Due (1)")
        self.assertContains(resp, "Paid (1)")
        self.assertContains(resp, reverse("sales_record_payment", args=[self.credit_inv.pk]))
        self.assertContains(resp, reverse("customer_overview", args=[self.customer.pk]))

        # Filter to Due only
        due_only = self.client.get(reverse("sales_list"), {"status": "due"})
        self.assertEqual(len(due_only.context["invoices"]), 1)
        self.assertEqual(due_only.context["invoices"][0].pk, self.credit_inv.pk)

        # Billing operator can view status but does not get Record Payment button
        self.client.force_login(self.billing)
        billing_list = self.client.get(reverse("sales_list"))
        self.assertContains(billing_list, "Due")
        self.assertNotContains(billing_list, reverse("sales_record_payment", args=[self.credit_inv.pk]))

    def test_record_payment_view_partial_full_guards_and_redirects(self):
        pay_url = reverse("sales_record_payment", args=[self.credit_inv.pk])

        # Unauthorized roles rejected
        for user in (self.billing, self.reader):
            self.client.force_login(user)
            self.assertEqual(self.client.get(pay_url).status_code, 403)
            self.assertEqual(self.client.post(pay_url, {}).status_code, 403)

        # Cross-tenant rejected with 404
        other_tenant, _, _, _, _ = sale_fixtures()
        other_acc = get_user_model().objects.create_user(
            username="other_acc", role="ACCOUNTANT", tenant=other_tenant
        )
        self.client.force_login(other_acc)
        self.assertEqual(self.client.get(pay_url).status_code, 404)

        self.client.force_login(self.accountant)
        # Overpayment rejected
        over = self.client.post(pay_url, {
            "submission_key": str(uuid4()),
            "voucher_date": "2026-11-05",
            "amount": "600.00",
            "payment_mode": "UPI",
        })
        self.assertContains(over, "Amount cannot exceed the pending balance")
        self.assertFalse(PaymentVoucher.unscoped_objects.exists())

        # Date before bill date rejected
        early = self.client.post(pay_url, {
            "submission_key": str(uuid4()),
            "voucher_date": "2026-10-31",
            "amount": "100.00",
            "payment_mode": "CASH",
        })
        self.assertContains(early, "Payment date cannot be earlier than the bill date")

        # Partial payment with safe next redirect to customer overview
        overview_url = reverse("customer_overview", args=[self.customer.pk])
        key = str(uuid4())
        resp = self.client.post(pay_url, {
            "submission_key": key,
            "voucher_date": "2026-11-05",
            "amount": "200.00",
            "payment_mode": "UPI",
            "reference_no": "UTR123",
            "next": overview_url,
        })
        self.assertRedirects(resp, overview_url)
        self.assertEqual(PaymentAllocation.unscoped_objects.count(), 1)
        self.assertEqual(PartyLedgerEntry.unscoped_objects.order_by("-created_at").first().running_balance, Decimal("304.00"))

        # External next URL is ignored and falls back to sales_detail
        resp_full = self.client.post(pay_url, {
            "submission_key": str(uuid4()),
            "voucher_date": "2026-11-06",
            "amount": "304.00",
            "payment_mode": "CASH",
            "next": "https://evil.example/phish",
        })
        detail_url = reverse("sales_detail", args=[self.credit_inv.pk])
        self.assertRedirects(resp_full, detail_url)

        detail = self.client.get(detail_url)
        self.assertContains(detail, "Paid")
        self.assertContains(detail, "UTR123")
        self.assertContains(detail, "200.00")
        self.assertContains(detail, "304.00")
        self.assertNotContains(detail, pay_url)

        # Already paid / cash invoices redirect cleanly
        self.assertRedirects(self.client.get(pay_url), detail_url)
        cash_pay_url = reverse("sales_record_payment", args=[self.cash_inv.pk])
        self.assertRedirects(self.client.get(cash_pay_url), reverse("sales_detail", args=[self.cash_inv.pk]))

    def test_customer_overview_and_customer_list_pending_summary(self):
        # Supplier-only party cannot be opened on customer overview
        supplier = Party.unscoped_objects.create(
            tenant=self.tenant, name="Only Supplier", party_type=Party.PartyType.SUPPLIER
        )
        other_tenant, other_customer, _, _, _ = sale_fixtures()

        set_current_tenant(str(self.tenant.pk))
        post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 6), amount=Decimal("200.00"), payment_mode="UPI",
            allocations=(InvoiceAllocation(self.credit_inv.pk, Decimal("200.00")),),
        )
        clear_tenant_context()

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("customer_overview", args=[supplier.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("customer_overview", args=[other_customer.pk])).status_code, 404)

        with patch("nmed.parties.views.timezone.localdate", return_value=date(2026, 11, 20)):
            overview = self.client.get(reverse("customer_overview", args=[self.customer.pk]))
        self.assertEqual(overview.context["total_billed"], Decimal("1008.00"))
        self.assertEqual(overview.context["total_paid"], Decimal("704.00"))
        self.assertEqual(overview.context["pending_total"], Decimal("304.00"))
        self.assertEqual(overview.context["overdue_count"], 1)
        self.assertEqual(overview.context["ledger_balance"], Decimal("304.00"))
        self.assertEqual(len(overview.context["pending_invoices"]), 1)
        self.assertContains(overview, "Partially Paid")
        self.assertContains(overview, "9d overdue")
        self.assertContains(overview, self.credit_inv.bill_number)
        self.assertContains(overview, self.cash_inv.bill_number)
        self.assertContains(overview, "RCPT-2026-27-0001")

        # Customer list displays link to overview and pending amount
        clist = self.client.get(reverse("party_list"), {"type": "customer"})
        self.assertContains(clist, reverse("customer_overview", args=[self.customer.pk]))
        self.assertContains(clist, "304.00")

        # Prefills work safely on New Sales Bill and New Voucher
        new_sale = self.client.get(f"{reverse('sales_create')}?customer={self.customer.pk}")
        self.assertEqual(new_sale.context["form"].initial.get("customer"), str(self.customer.pk))
        bad_sale = self.client.get(f"{reverse('sales_create')}?customer={other_customer.pk}")
        self.assertNotIn("customer", bad_sale.context["form"].initial)

        new_voucher = self.client.get(f"{reverse('voucher_create')}?party={self.customer.pk}&type=RECEIPT")
        self.assertEqual(new_voucher.context["form"].initial.get("party"), str(self.customer.pk))
        self.assertEqual(new_voucher.context["form"].initial.get("voucher_type"), "RECEIPT")

    def test_returned_full_unpaid_credit_invoice_status(self):
        set_current_tenant(str(self.tenant.pk))
        item = SalesItem.objects.get(invoice=self.credit_inv)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.credit_inv.pk,
            return_date=date(2026, 11, 2), reason="Full return",
            lines=[ReturnLine(item.pk, item.qty, item.free_qty, False)],
        )
        inv = annotate_sales_invoices(SalesInvoice.objects.filter(pk=self.credit_inv.pk)).get()
        summary = attach_payment_summary(inv, today=date(2026, 11, 20) + timedelta(days=5))
        self.assertEqual(summary.status, "RETURNED")
        self.assertEqual(summary.status_label, "Returned")
        self.assertEqual(summary.outstanding_amount, Decimal("0.00"))
