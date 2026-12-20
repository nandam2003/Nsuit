import csv
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.billing.models import SalesItem
from nmed.billing.return_service import ReturnLine, post_sales_return
from nmed.billing.services import SalesLine, post_sale
from nmed.billing.test_services import sale_fixtures
from nmed.inventory.models import QuarantinedStock
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseItem
from nmed.purchasing.return_service import PurchaseReturnLine, post_purchase_return
from nmed.purchasing.services import PurchaseLine, receive_purchase


def rows(response):
    return list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))


class PnlPeriodTests(SimpleTestCase):
    def test_preset_boundaries_including_financial_year_rollover(self):
        from nmed.reports.views import _pnl_range

        with patch("django.utils.timezone.localdate", return_value=date(2027, 2, 15)):
            expected = {
                "3m": (date(2026, 12, 1), date(2027, 2, 15)),
                "6m": (date(2026, 9, 1), date(2027, 2, 15)),
                "12m": (date(2026, 3, 1), date(2027, 2, 15)),
                "fy": (date(2026, 4, 1), date(2027, 2, 15)),
                "q1": (date(2026, 4, 1), date(2026, 6, 30)),
                "q2": (date(2026, 7, 1), date(2026, 9, 30)),
                "q3": (date(2026, 10, 1), date(2026, 12, 31)),
                "q4": (date(2027, 1, 1), date(2027, 3, 31)),
            }
            for period, dates in expected.items():
                with self.subTest(period=period):
                    self.assertEqual(_pnl_range(QueryDict(f"period={period}")), (period, *dates))
        with patch("django.utils.timezone.localdate", return_value=date(2028, 4, 1)):
            self.assertEqual(_pnl_range(QueryDict("period=fy")), ("fy", date(2028, 4, 1), date(2028, 4, 1)))
            self.assertEqual(_pnl_range(QueryDict("period=q4")), ("q4", date(2029, 1, 1), date(2029, 3, 31)))


class ReportTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, self.product, self.batch, line = sale_fixtures()
        self.product.name = "=UNSAFE"
        self.product.save()
        self.batch.batch_number = "@ABC"
        self.batch.save()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.supplier = Party.unscoped_objects.create(
            tenant=self.tenant, name="Supplier", party_type="SUPPLIER", state_code="37"
        )
        receive_purchase(
            supplier_id=self.supplier.pk, bill_date=date(2026, 11, 28),
            supplier_invoice_no="SUP-1", supplier_invoice_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT",
            lines=[PurchaseLine(
                product_id=self.product.pk, batch_number="P", expiry_date=date(2030, 8, 31),
                mrp=Decimal("100"), quantity=1, free_quantity=0,
                rate=Decimal("10"), sale_rate=Decimal("60"), discount_pct=Decimal("0"),
                gst_rate=Decimal("12"),
            )],
        )
        clear_tenant_context()
        self.accountant = get_user_model().objects.create_user(
            username="accountant", role="ACCOUNTANT", tenant=self.tenant
        )
        self.reader = get_user_model().objects.create_user(username="reader", role="READONLY", tenant=self.tenant)

    def tearDown(self):
        clear_tenant_context()

    def test_stock_valuation_escapes_spreadsheet_formulas(self):
        self.client.force_login(self.accountant)
        result = rows(self.client.get(reverse("stock_valuation")))
        original = next(row for row in result if row["Batch"] == "'@ABC")
        self.assertEqual(original["Product"], "'=UNSAFE")
        self.assertEqual(original["Quantity"], "39")
        self.assertEqual(original["Cost value"], "1170.00")
        self.assertEqual(original["MRP value"], "3900.00")

    def test_stock_valuation_includes_return_holding_separately(self):
        QuarantinedStock.unscoped_objects.create(
            tenant=self.tenant, batch=self.batch, quantity=4, source_return_item_id=uuid4()
        )
        self.client.force_login(self.accountant)
        result = rows(self.client.get(reverse("stock_valuation")))
        held = next(row for row in result if row["Quarantined"] == "Return holding")
        self.assertEqual((held["Quantity"], held["Cost value"]), ("4", "120.00"))

    def test_registers_and_hsn_include_only_requested_month(self):
        self.client.force_login(self.accountant)
        sales = rows(self.client.get(reverse("sales_register"), {"month": "2026-11"}))
        self.assertEqual(len(sales), 1)
        self.assertEqual(sales[0]["Net"], "504.00")
        self.assertEqual(sales[0]["Customer"], "Customer")
        self.assertEqual(rows(self.client.get(reverse("sales_register"), {"month": "2026-10"})), [])
        hsn = rows(self.client.get(reverse("sales_hsn_summary"), {"month": "2026-11"}))
        self.assertEqual((hsn[0]["Quantity"], hsn[0]["Free quantity"]), ("10", "1"))
        purchases = rows(self.client.get(reverse("purchase_register"), {"month": "2026-11"}))
        self.assertEqual((len(purchases), purchases[0]["Supplier invoice"]), (1, "SUP-1"))
        self.supplier.name = "Changed"
        self.supplier.save()
        purchases = rows(self.client.get(reverse("purchase_register"), {"month": "2026-11"}))
        self.assertEqual((purchases[0]["Supplier"], purchases[0]["Identity source"]), ("Supplier", "Snapshot"))
        self.assertEqual(self.client.get(reverse("sales_register"), {"month": "2026-13"}).status_code, 400)

    def test_b2b_b2c_and_separate_return_registers(self):
        set_current_tenant(str(self.tenant.pk))
        item = SalesItem.objects.get(invoice=self.invoice)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 29),
            reason="", lines=[ReturnLine(item.pk, 3, 0, False)],
        )
        purchase_item = PurchaseItem.objects.get()
        post_purchase_return(
            submission_key=uuid4(), invoice_id=purchase_item.invoice_id, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="", lines=[PurchaseReturnLine(purchase_item.pk, 1, 0)],
        )
        self.customer.gstin = ""
        self.customer.save()
        line = SalesLine(
            product_id=self.batch.product_id, batch_id=self.batch.pk, quantity=1, free_quantity=0,
            rate=Decimal("100"), discount_pct=Decimal("0"),
        )
        post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        clear_tenant_context()
        self.client.force_login(self.accountant)
        month = {"month": "2026-11"}
        b2b = rows(self.client.get(reverse("sales_gst_summary", args=["b2b"]), month))
        b2c = rows(self.client.get(reverse("sales_gst_summary", args=["b2c"]), month))
        self.assertEqual((len(b2b), b2b[0]["Taxable"]), (1, "450.00"))
        self.assertEqual((len(b2c), b2c[0]["Taxable"]), (1, "100.00"))
        credit = rows(self.client.get(reverse("credit_note_register"), month))
        debit = rows(self.client.get(reverse("debit_note_register"), month))
        self.assertEqual((credit[0]["Credit"], debit[0]["Debit"]), ("151.20", "11.20"))
        self.assertEqual(self.client.get(reverse("sales_gst_summary", args=["other"]), month).status_code, 400)

    def test_reports_require_role_and_never_include_other_agency(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("report_index")).status_code, 403)
        self.assertEqual(self.client.get(reverse("stock_valuation")).status_code, 403)
        other, _, _, _, _ = sale_fixtures()
        user = get_user_model().objects.create_user(username="other", tenant=other, role="ACCOUNTANT")
        self.client.force_login(user)
        self.assertEqual(rows(self.client.get(reverse("sales_register"), {"month": "2026-11"})), [])
        self.assertNotContains(self.client.get(reverse("stock_valuation")), "=UNSAFE")

    def test_pnl_calculation_endpoints_and_permissions(self):
        from nmed.reports.pnl_service import pnl_for_range

        # Initial 2026-11: sale taxable=450.00, purchase taxable=10.00 => profit=440.00
        set_current_tenant(str(self.tenant.pk))
        month_pnl = pnl_for_range(self.tenant.pk, date(2026, 11, 1), date(2026, 11, 30))
        self.assertEqual(month_pnl.revenue, Decimal("450.00"))
        self.assertEqual(month_pnl.cogs, Decimal("10.00"))
        self.assertEqual(month_pnl.gross_profit, Decimal("440.00"))

        # Post partial sales return (3 units -> 135.00 taxable) and purchase return (1 unit -> 10.00 taxable)
        item = SalesItem.objects.get(invoice=self.invoice)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 29),
            reason="", lines=[ReturnLine(item.pk, 3, 0, False)],
        )
        purchase_item = PurchaseItem.objects.get()
        post_purchase_return(
            submission_key=uuid4(), invoice_id=purchase_item.invoice_id, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="", lines=[PurchaseReturnLine(purchase_item.pk, 1, 0)],
        )
        updated_pnl = pnl_for_range(self.tenant.pk, date(2026, 11, 1), date(2026, 11, 30))
        clear_tenant_context()
        self.assertEqual(updated_pnl.revenue, Decimal("315.00"))
        self.assertEqual(updated_pnl.cogs, Decimal("0.00"))
        self.assertEqual(updated_pnl.gross_profit, Decimal("315.00"))

        # Readonly user cannot access P&L endpoints or see dashboard widget
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("pnl_report")).status_code, 403)
        self.assertEqual(self.client.get(reverse("pnl_json")).status_code, 403)
        self.assertEqual(self.client.get(reverse("pnl_csv")).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard")), "dash-pnl-chart")

        # Accountant can access P&L report, JSON (including bad months param), CSV, and dashboard widget
        self.client.force_login(self.accountant)
        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, "dash-pnl-chart")

        report = self.client.get(reverse("pnl_report"))
        self.assertEqual(report.status_code, 200)
        self.assertContains(report, "Profit &amp; Loss Report")

        json_resp = self.client.get(reverse("pnl_json"), {"months": "6"})
        self.assertEqual(json_resp.status_code, 200)
        self.assertEqual(len(json_resp.json()["data"]), 6)

        bad_json = self.client.get(reverse("pnl_json"), {"months": "invalid"})
        self.assertEqual(bad_json.status_code, 200)
        self.assertEqual(len(bad_json.json()["data"]), 12)

        csv_rows = rows(self.client.get(reverse("pnl_csv"), {"start": "2026-11-01", "end": "2026-11-30"}))
        self.assertEqual(len(csv_rows), 1)
        nov = next(r for r in csv_rows if r["Period"] == "Nov 2026")
        self.assertEqual((nov["Net sales (taxable)"], nov["Net purchases (taxable)"], nov["Sales less purchases"]), ("315.00", "0.00", "315.00"))

    def test_pnl_selected_dates_returns_and_export_match(self):
        set_current_tenant(str(self.tenant.pk))
        item = SalesItem.objects.get(invoice=self.invoice)
        post_sales_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 29),
            reason="", lines=[ReturnLine(item.pk, 3, 0, False)],
        )
        purchase_item = PurchaseItem.objects.get()
        post_purchase_return(
            submission_key=uuid4(), invoice_id=purchase_item.invoice_id, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="", lines=[PurchaseReturnLine(purchase_item.pk, 1, 0)],
        )
        clear_tenant_context()
        self.client.force_login(self.accountant)
        dates = {"start": "2026-11-28", "end": "2026-12-01"}
        report = self.client.get(reverse("pnl_report"), dates)
        self.assertEqual(report.status_code, 200)
        summary = report.context["summary"]
        self.assertEqual(
            (summary.sales_taxable, summary.sales_returns, summary.purchase_taxable, summary.purchase_returns),
            (Decimal("450"), Decimal("135"), Decimal("10"), Decimal("10")),
        )
        self.assertEqual((summary.revenue, summary.cogs, summary.gross_profit), (Decimal("315"), Decimal("0"), Decimal("315")))
        self.assertEqual([row.label for row in report.context["months"]], ["Nov 2026", "Dec 2026"])
        self.assertContains(report, "Not an accounting profit calculation")
        self.assertContains(report, "start=2026-11-28&amp;end=2026-12-01")
        csv_rows = rows(self.client.get(reverse("pnl_csv"), dates))
        self.assertEqual((csv_rows[0]["From"], csv_rows[0]["To"]), ("2026-11-28", "2026-11-30"))
        self.assertEqual((csv_rows[1]["From"], csv_rows[1]["To"]), ("2026-12-01", "2026-12-01"))
        self.assertEqual(csv_rows[0]["Net sales (taxable)"], "315.00")

        one_day = self.client.get(reverse("pnl_report"), {"start": "2026-11-29", "end": "2026-11-29"})
        summary = one_day.context["summary"]
        self.assertEqual((summary.revenue, summary.cogs, summary.gross_profit), (Decimal("-135"), Decimal("-10"), Decimal("-125")))
        self.assertIsNone(summary.profit_pct)
        self.assertEqual(rows(self.client.get(reverse("pnl_csv"), {"start": "2026-11-29", "end": "2026-11-29"}))[0]["Difference / sales %"], "")

    def test_pnl_range_validation_and_tenant_isolation(self):
        self.client.force_login(self.accountant)
        for dates in (
            {"start": "2026-11-01"}, {"start": "", "end": ""},
            {"start": "bad", "end": "2026-11-30"},
            {"start": "2026-02-30", "end": "2026-03-01"},
            {"start": "2026-12-01", "end": "2026-11-01"},
            {"start": "2024-01-01", "end": "2026-01-01"},
        ):
            for name in ("pnl_report", "pnl_csv"):
                with self.subTest(dates=dates, endpoint=name):
                    self.assertEqual(self.client.get(reverse(name), dates).status_code, 400)
        other, _, _, _, _ = sale_fixtures()
        user = get_user_model().objects.create_user(username="other-pnl", tenant=other, role="ACCOUNTANT")
        self.client.force_login(user)
        dates = {"start": "2026-11-28", "end": "2026-11-28"}
        response = self.client.get(reverse("pnl_report"), dates)
        self.assertEqual(response.context["summary"].revenue, Decimal("0"))
        self.assertEqual(rows(self.client.get(reverse("pnl_csv"), dates))[0]["Net sales (taxable)"], "0.00")

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 27))
    def test_pnl_default_period_ends_today(self, localdate):
        self.client.force_login(self.accountant)
        report = self.client.get(reverse("pnl_report"))
        self.assertEqual((report.context["start"], report.context["end"]), (date(2025, 12, 1), date(2026, 11, 27)))
        self.assertEqual(report.context["summary"].revenue, Decimal("0"))
        self.assertEqual(report.context["months"][-1].revenue, Decimal("0"))
        self.assertEqual(self.client.get(reverse("pnl_json"), {"months": 1}).json()["data"][0]["revenue"], 0)
        self.assertEqual(rows(self.client.get(reverse("pnl_csv")))[-1]["To"], "2026-11-27")

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 30))
    def test_pnl_preset_persistence_and_dashboard_data(self, localdate):
        self.client.force_login(self.accountant)
        report_url = reverse("pnl_report")
        response = self.client.get(report_url, {"period": "q3"})
        self.assertEqual((response.context["start"], response.context["end"]), (date(2026, 10, 1), date(2026, 12, 31)))
        self.assertEqual(self.client.get(report_url).context["period"], "q3")
        data = self.client.get(reverse("pnl_json"), {"period": "q3"}).json()
        self.assertEqual((data["start"], data["end"]), ("2026-10-01", "2026-12-31"))
        self.assertEqual(data["summary"]["difference"], 440)
        self.assertEqual(len(data["data"]), 3)
        custom = {"period": "custom", "start": "2026-11-28", "end": "2026-11-28"}
        self.client.get(report_url, custom)
        restored = self.client.get(report_url)
        self.assertEqual((restored.context["period"], restored.context["start"], restored.context["end"]), ("custom", date(2026, 11, 28), date(2026, 11, 28)))
        self.assertEqual(self.client.get(reverse("pnl_json"), custom).status_code, 400)
        self.assertEqual(self.client.get(report_url, {"period": "invalid"}).status_code, 400)
        self.assertEqual(self.client.get(report_url).context["period"], "custom")
        self.assertEqual(self.client.get(report_url, {"period": "12m"}).context["period"], "12m")
        self.assertEqual(self.client.get(report_url).context["period"], "12m")

    def test_pnl_saved_rolling_period_updates_with_today(self):
        self.client.force_login(self.accountant)
        with patch("django.utils.timezone.localdate", return_value=date(2026, 11, 30)):
            self.client.get(reverse("pnl_report"), {"period": "3m"})
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 1)):
            report = self.client.get(reverse("pnl_report"))
        self.assertEqual((report.context["start"], report.context["end"]), (date(2026, 10, 1), date(2026, 12, 1)))

    def test_pnl_persisted_preference_is_scoped_to_user_and_tenant(self):
        self.client.force_login(self.accountant)
        self.client.get(reverse("pnl_report"), {"period": "q1"})
        other = get_user_model().objects.create_user(username="another-accountant", role="ACCOUNTANT", tenant=self.tenant)
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("pnl_report")).context["period"], "12m")

    @patch("django.utils.timezone.localdate", return_value=date(2026, 11, 30))
    def test_dashboard_insights_expenses_and_sidebar(self, localdate):
        from nmed.ledger.models import PaymentVoucher
        from nmed.purchasing.models import PurchaseInvoice
        from nmed.reports.pnl_service import expenses_for_range

        set_current_tenant(str(self.tenant.pk))
        purchase = PurchaseInvoice.objects.get()
        PaymentVoucher.objects.create(
            tenant=self.tenant,
            voucher_type=PaymentVoucher.VoucherType.PAYMENT,
            party=purchase.supplier,
            voucher_number="PAY-1",
            voucher_date=date(2026, 11, 29),
            amount=Decimal("25.00"),
        )
        PaymentVoucher.objects.create(
            tenant=self.tenant,
            voucher_type=PaymentVoucher.VoucherType.REFUND,
            party=self.invoice.customer,
            voucher_number="REF-1",
            voucher_date=date(2026, 11, 29),
            amount=Decimal("5.00"),
        )
        exp = expenses_for_range(self.tenant.pk, date(2026, 11, 1), date(2026, 11, 30))
        clear_tenant_context()

        self.assertEqual(exp.net_purchases_taxable, Decimal("10.00"))
        self.assertEqual(exp.net_input_gst, Decimal("1.20"))
        self.assertEqual(exp.freight_and_adjustments, Decimal("0.00"))
        self.assertEqual(exp.round_off, Decimal("-0.20"))
        self.assertEqual(exp.total_expenses, Decimal("11.00"))
        self.assertEqual(
            exp.net_purchases_taxable + exp.net_input_gst + exp.freight_and_adjustments + exp.round_off,
            exp.total_expenses,
        )
        self.assertEqual(exp.supplier_payments, Decimal("25.00"))
        self.assertEqual(exp.customer_refunds, Decimal("5.00"))
        self.assertEqual(exp.cash_outflow, Decimal("30.00"))
        self.assertEqual(exp.purchase_bill_count, 1)

        # Readonly user sees reorganized sidebar but no financial insight widgets
        self.client.force_login(self.reader)
        reader_dash = self.client.get(reverse("dashboard"))
        self.assertEqual(reader_dash.status_code, 200)
        self.assertNotContains(reader_dash, 'class="hero-card')
        self.assertNotContains(reader_dash, "Financial overview")
        self.assertNotContains(reader_dash, "dash-expenses-card")
        self.assertNotContains(reader_dash, "dash-pnl-chart")

        # Accountant sees both insight widgets, no hero cards, and organized sidebar
        self.client.force_login(self.accountant)
        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)
        self.assertNotContains(dash, 'class="hero-card')
        self.assertContains(dash, "dash-pnl-chart")
        self.assertContains(dash, "dash-expenses-card")
        self.assertContains(dash, "Total Expenses")

        html = dash.content.decode("utf-8")
        # Verify sidebar section ordering and grouping
        sales_pos = html.index(">Sales<")
        purchases_pos = html.index(">Purchases<")
        inventory_pos = html.index(">Inventory<")
        reports_pos = html.index(">Reports<")
        self.assertTrue(inventory_pos < sales_pos < purchases_pos < reports_pos)
        self.assertTrue(sales_pos < html.index("Customers") < purchases_pos)
        self.assertTrue(purchases_pos < html.index("Suppliers") < reports_pos)
        self.assertTrue(purchases_pos < html.index("Manufacturers") < reports_pos)

        # Verify pnl_json exposes expenses matching the database
        payload = self.client.get(reverse("pnl_json"), {"period": "q3"}).json()
        self.assertEqual(payload["expenses"]["round_off"], -0.2)
        self.assertEqual(payload["expenses"]["total_expenses"], 11.0)
        self.assertEqual(payload["expenses"]["cash_outflow"], 30.0)
        self.assertEqual(payload["expenses"]["purchase_bill_count"], 1)
        self.assertEqual(payload["summary"]["difference_pct"], 97.78)

    def test_expenses_reconcile_after_full_purchase_return(self):
        from nmed.purchasing.models import PurchaseInvoice, PurchaseItem
        from nmed.purchasing.return_service import PurchaseReturnLine, post_purchase_return
        from nmed.reports.pnl_service import expenses_for_range

        set_current_tenant(str(self.tenant.pk))
        purchase = PurchaseInvoice.objects.get()
        item = PurchaseItem.objects.get(invoice=purchase)
        post_purchase_return(
            submission_key=uuid4(), invoice_id=purchase.pk, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="Full return", lines=[PurchaseReturnLine(item.pk, 1, 0)],
        )
        exp = expenses_for_range(self.tenant.pk, date(2026, 11, 1), date(2026, 11, 30))
        clear_tenant_context()

        self.assertEqual(exp.net_purchases_taxable, Decimal("0.00"))
        self.assertEqual(exp.net_input_gst, Decimal("0.00"))
        self.assertEqual(exp.freight_and_adjustments, Decimal("0.00"))
        self.assertEqual(exp.round_off, Decimal("-0.20"))
        self.assertEqual(exp.total_expenses, Decimal("-0.20"))
        self.assertEqual(exp.return_note_count, 1)
        self.assertEqual(
            exp.net_purchases_taxable + exp.net_input_gst + exp.freight_and_adjustments + exp.round_off,
            exp.total_expenses,
        )

    def test_pnl_profit_pct_uses_half_up_rounding(self):
        from nmed.reports.pnl_service import PnLMonth

        # 1.005 / 100 * 100 = 1.005% -> ROUND_HALF_UP gives 1.01% (not banker's 1.00%)
        month = PnLMonth(
            year=2026, month=11, revenue=Decimal("2000.00"), cogs=Decimal("1979.90"),
            gross_profit=Decimal("20.10"), sales_net=Decimal("0"), purchase_net=Decimal("0"),
        )
        self.assertEqual(month.profit_pct, Decimal("1.01"))
