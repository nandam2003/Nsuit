from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from nmed.billing.models import SalesInvoice
from nmed.billing.test_services import sale_fixtures
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseInvoice
from rest_framework.test import APIClient

from nsuite_core.context import clear_tenant_context, get_current_tenant_id


class JwtApiTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, self.product, self.batch, _ = sale_fixtures()
        self.other, _, self.other_product, self.other_batch, _ = sale_fixtures()
        self.supplier = Party.unscoped_objects.create(
            tenant=self.tenant, name="Supplier", party_type="SUPPLIER", state_code="37"
        )
        self.user = get_user_model().objects.create_user(
            username="operator", password="test-password", tenant=self.tenant, role="BILLING"
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", password="test-password", tenant=self.tenant, role="READONLY"
        )
        self.client = APIClient()

    def tearDown(self):
        clear_tenant_context()

    def authenticate(self, username):
        response = self.client.post(reverse("token_obtain_pair"), {
            "username": username, "password": "test-password"
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")

    def test_jwt_tenant_scoping_and_no_context_leak(self):
        self.authenticate("operator")
        products = self.client.get(reverse("api_products"))
        self.assertEqual(products.status_code, 200)
        self.assertIn("no-store", products["Cache-Control"])
        self.assertEqual([item["id"] for item in products.data], [str(self.product.pk)])
        batches = self.client.get(reverse("api_batches"))
        self.assertEqual([item["id"] for item in batches.data], [str(self.batch.pk)])
        parties = self.client.get(reverse("api_parties"))
        self.assertEqual({item["id"] for item in parties.data}, {str(self.customer.pk), str(self.supplier.pk)})
        self.assertIsNone(get_current_tenant_id())

    def test_sales_api_posts_through_service_and_rejects_replay(self):
        self.authenticate("operator")
        data = {
            "submission_key": str(uuid4()), "customer_id": str(self.customer.pk),
            "bill_date": "2026-11-28", "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "lines": [{"batch_id": str(self.batch.pk), "quantity": 10, "free_quantity": 1,
                       "unit": "STRIP", "rate": "50", "discount_pct": "10"}],
        }
        response = self.client.post(reverse("api_sales"), data, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["net_amount"], "504.00")
        self.assertEqual(response.data["items"][0]["product_name"], "Medicine")
        self.assertEqual(self.client.post(reverse("api_sales"), data, format="json").status_code, 400)
        self.assertEqual(SalesInvoice.unscoped_objects.count(), 1)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 390)

    def test_cross_tenant_sale_and_readonly_write_are_rejected(self):
        data = {
            "submission_key": str(uuid4()), "customer_id": str(self.customer.pk),
            "bill_date": "2026-11-28", "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "lines": [{"batch_id": str(self.other_batch.pk), "quantity": 1, "unit": "UNIT", "rate": "1"}],
        }
        self.authenticate("operator")
        self.assertEqual(self.client.post(reverse("api_sales"), data, format="json").status_code, 400)
        self.authenticate("reader")
        self.assertEqual(self.client.post(reverse("api_sales"), data, format="json").status_code, 403)
        self.assertEqual(self.client.get(reverse("api_sales")).status_code, 200)
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_purchase_api_posts_and_rejects_other_tenant_product(self):
        self.authenticate("operator")
        data = {
            "supplier_id": str(self.supplier.pk), "bill_date": "2026-11-28",
            "supplier_invoice_no": "SUP-1", "supplier_invoice_date": "2026-11-28",
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT", "rate_inclusive": True,
            "lines": [{"product_id": str(self.product.pk), "batch_number": "NEW", "expiry_date": "2030-08-31",
                       "mrp": "120", "quantity": 1, "unit": "UNIT", "rate": "112", "sale_rate": "120",
                       "gst_rate": "12"}],
        }
        response = self.client.post(reverse("api_purchases"), data, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["net_amount"], "112.00")
        data["supplier_invoice_no"] = "SUP-2"
        data["lines"][0]["product_id"] = str(self.other_product.pk)
        self.assertEqual(self.client.post(reverse("api_purchases"), data, format="json").status_code, 400)
        self.assertEqual(PurchaseInvoice.unscoped_objects.count(), 1)

    def test_jwt_user_without_agency_cannot_query(self):
        get_user_model().objects.create_user(username="unassigned", password="test-password")
        self.authenticate("unassigned")
        self.assertEqual(self.client.get(reverse("api_products")).status_code, 401)
        self.assertIsNone(get_current_tenant_id())

    def test_return_and_voucher_apis_use_the_same_services(self):
        self.authenticate("operator")
        sale = self.client.post(reverse("api_sales"), {
            "submission_key": str(uuid4()), "customer_id": str(self.customer.pk),
            "bill_date": "2026-11-28", "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "lines": [{"batch_id": str(self.batch.pk), "quantity": 10, "free_quantity": 1,
                       "unit": "STRIP", "rate": "50", "discount_pct": "10"}],
        }, format="json")
        self.assertEqual(sale.status_code, 201)
        invoice_id, item_id = sale.data["id"], sale.data["items"][0]["id"]
        self.assertEqual(self.client.get(reverse("api_sale_detail", args=[invoice_id])).status_code, 200)
        note = self.client.post(reverse("api_sales_returns"), {
            "submission_key": str(uuid4()), "invoice_id": invoice_id, "return_date": "2026-11-29",
            "lines": [{"original_item_id": item_id, "quantity": 3, "free_quantity": 0, "quarantine": True}],
        }, format="json")
        self.assertEqual(note.status_code, 201)
        self.assertEqual(note.data["net_amount"], "151.20")
        voucher = {
            "submission_key": str(uuid4()), "party_id": str(self.customer.pk), "voucher_type": "RECEIPT",
            "voucher_date": "2026-11-30", "amount": "352.80", "payment_mode": "CASH",
            "allocations": [{"invoice_id": invoice_id, "amount": "352.80"}],
        }
        self.assertEqual(self.client.post(reverse("api_vouchers"), voucher, format="json").status_code, 403)
        get_user_model().objects.create_user(
            username="accountant", password="test-password", tenant=self.tenant, role="ACCOUNTANT"
        )
        self.authenticate("accountant")
        receipt = self.client.post(reverse("api_vouchers"), voucher, format="json")
        self.assertEqual(receipt.status_code, 201)
        self.assertEqual(receipt.data["allocations"][0]["amount"], "352.80")
        self.assertEqual(self.client.post(reverse("api_vouchers"), voucher, format="json").status_code, 400)

    def test_purchase_return_api_posts_debit_note(self):
        self.authenticate("operator")
        purchase = self.client.post(reverse("api_purchases"), {
            "supplier_id": str(self.supplier.pk), "bill_date": "2026-11-28",
            "supplier_invoice_no": "SUP-1", "supplier_invoice_date": "2026-11-28",
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "lines": [{"product_id": str(self.product.pk), "batch_number": "NEW", "expiry_date": "2030-08-31",
                       "mrp": "120", "quantity": 1, "unit": "UNIT", "rate": "100", "sale_rate": "120",
                       "gst_rate": "12"}],
        }, format="json")
        self.assertEqual(purchase.status_code, 201)
        invoice_id, item_id = purchase.data["id"], purchase.data["items"][0]["id"]
        self.assertEqual(self.client.get(reverse("api_purchase_detail", args=[invoice_id])).status_code, 200)
        note = self.client.post(reverse("api_purchase_returns"), {
            "submission_key": str(uuid4()), "invoice_id": invoice_id, "return_date": "2026-11-29",
            "reason": "EXCESS", "lines": [{"original_item_id": item_id, "quantity": 1}],
        }, format="json")
        self.assertEqual(note.status_code, 201)
        self.assertEqual(note.data["net_amount"], "112.00")

    def test_supplier_payment_can_allocate_purchase_via_api(self):
        self.authenticate("operator")
        purchase = self.client.post(reverse("api_purchases"), {
            "supplier_id": str(self.supplier.pk), "bill_date": "2026-11-28",
            "supplier_invoice_no": "SUP-1", "supplier_invoice_date": "2026-11-28",
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "lines": [{"product_id": str(self.product.pk), "batch_number": "NEW", "expiry_date": "2030-08-31",
                       "mrp": "120", "quantity": 1, "unit": "UNIT", "rate": "100", "sale_rate": "120",
                       "gst_rate": "12"}],
        }, format="json")
        self.assertEqual(purchase.status_code, 201)
        get_user_model().objects.create_user(
            username="accountant", password="test-password", tenant=self.tenant, role="ACCOUNTANT"
        )
        self.authenticate("accountant")
        response = self.client.post(reverse("api_vouchers"), {
            "submission_key": str(uuid4()), "party_id": str(self.supplier.pk), "voucher_type": "PAYMENT",
            "voucher_date": "2026-11-29", "amount": "50", "payment_mode": "CASH",
            "purchase_allocations": [{"invoice_id": purchase.data["id"], "amount": "50"}],
        }, format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["purchase_allocations"][0]["amount"], "50.00")
