import csv
from datetime import date
from decimal import Decimal
from io import StringIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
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
                mrp=Decimal("100"), quantity=1, free_quantity=0, unit="UNIT",
                rate=Decimal("10"), sale_rate=Decimal("6"), discount_pct=Decimal("0"),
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
        self.assertEqual(original["Quantity (base units)"], "390")
        self.assertEqual(original["Cost value"], "1170.00")
        self.assertEqual(original["MRP value"], "3900.00")

    def test_stock_valuation_includes_return_holding_separately(self):
        QuarantinedStock.unscoped_objects.create(
            tenant=self.tenant, batch=self.batch, quantity=40, source_return_item_id=uuid4()
        )
        self.client.force_login(self.accountant)
        result = rows(self.client.get(reverse("stock_valuation")))
        held = next(row for row in result if row["Quarantined"] == "Return holding")
        self.assertEqual((held["Quantity (base units)"], held["Cost value"]), ("40", "120.00"))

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
            batch_id=self.batch.pk, quantity=1, free_quantity=0, unit="UNIT",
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

        csv_rows = rows(self.client.get(reverse("pnl_csv")))
        self.assertEqual(len(csv_rows), 12)
        nov = next(r for r in csv_rows if r["Period"] == "Nov 2026")
        self.assertEqual((nov["Revenue (Taxable)"], nov["COGS (Taxable)"], nov["Gross Profit"]), ("315.00", "0.00", "315.00"))
