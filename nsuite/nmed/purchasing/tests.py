from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.catalog.models import Manufacturer, Product
from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import PurchaseInvoice, PurchaseItem
from .services import PurchaseLine, receive_purchase


def purchase_fixtures():
    tenant = Tenant.objects.create(name="Agency", address="Address", phone="1", state_code="37")
    supplier = Party.unscoped_objects.create(
        tenant=tenant, name="Supplier", party_type=Party.PartyType.SUPPLIER, state_code="37",
        gstin="123456789012345",
    )
    manufacturer = Manufacturer.unscoped_objects.create(tenant=tenant, name="Brand", short_code="BR")
    product = Product.unscoped_objects.create(
        tenant=tenant, name="Medicine", manufacturer=manufacturer, gst_rate=Decimal("12"),
        unit_label="Strip",
    )
    line = PurchaseLine(
        product_id=product.pk, batch_number="ABC", expiry_date=date(2030, 8, 31),
        mrp=Decimal("100"), quantity=10, free_quantity=1,
        rate=Decimal("50"), sale_rate=Decimal("60"), discount_pct=Decimal("10"),
        gst_rate=Decimal("12"),
    )
    return tenant, supplier, product, line


class PurchaseServiceTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, self.product, self.line = purchase_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.data = {
            "supplier_id": self.supplier.pk, "bill_date": date(2026, 11, 28),
            "supplier_invoice_no": "SUP-1", "supplier_invoice_date": date(2026, 11, 27),
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT", "lines": [self.line],
        }

    def tearDown(self):
        clear_tenant_context()

    def test_purchase_posts_snapshots_stock_tax_and_supplier_credit(self):
        invoice = receive_purchase(**self.data)
        batch = Batch.objects.get()
        item = PurchaseItem.objects.get()
        self.assertEqual(invoice.status, "FINAL")
        self.assertEqual(invoice.bill_number, "PUR-2026-27-0001")
        self.assertEqual((invoice.gross_amount, invoice.total_discount, invoice.net_amount),
                         (Decimal("500"), Decimal("50"), Decimal("504")))
        self.assertEqual((invoice.cgst_amount, invoice.sgst_amount), (Decimal("27"), Decimal("27")))
        self.assertEqual((batch.current_qty, batch.purchase_rate), (11, Decimal("40.9091")))
        self.assertEqual((item.unpacked_qty, item.unpacked_free_qty), (10, 1))
        self.assertEqual((item.product_name, item.mfr_code), ("Medicine", "BR"))
        self.assertEqual(StockMovement.objects.get().qty_change, 11)
        ledger = PartyLedgerEntry.objects.get()
        self.assertEqual((ledger.debit, ledger.credit, ledger.running_balance),
                         (Decimal("0"), Decimal("504"), Decimal("-504")))
        self.supplier.name = "Changed"
        self.supplier.save()
        invoice.refresh_from_db()
        self.assertEqual(invoice.supplier_snapshot["name"], "Supplier")

    def test_repeat_receipt_updates_batch_and_cash_settles(self):
        receive_purchase(**self.data)
        invoice = receive_purchase(**{
            **self.data, "supplier_invoice_no": "SUP-2", "payment_mode": "CASH",
            "lines": [replace(self.line, rate=Decimal("40"), discount_pct=Decimal("0"))],
        })
        batch = Batch.objects.get()
        self.assertEqual(batch.current_qty, 22)
        self.assertEqual(batch.purchase_rate, Decimal("38.6364"))
        self.assertEqual(invoice.net_amount, Decimal("448"))
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("-504"), Decimal("-952"), Decimal("-504")])

    def test_gst_inclusive_purchase_posts_tax_exclusive_stock_value(self):
        invoice = receive_purchase(**{
            **self.data, "rate_inclusive": True,
            "lines": [replace(
                self.line, quantity=1, free_quantity=0,
                rate=Decimal("112"), discount_pct=Decimal("0"),
            )],
        })
        self.assertTrue(invoice.purchase_rate_inclusive)
        self.assertEqual((invoice.taxable_amount, invoice.cgst_amount, invoice.sgst_amount, invoice.net_amount),
                         (Decimal("100"), Decimal("6"), Decimal("6"), Decimal("112")))
        self.assertEqual(Batch.objects.get().purchase_rate, Decimal("100"))

    def test_purchase_freight_and_adjustment_are_included_in_net(self):
        invoice = receive_purchase(**{
            **self.data, "freight": Decimal("5"), "adjustment": Decimal("-0.25"),
        })
        self.assertEqual((invoice.net_amount, invoice.round_off), (Decimal("509"), Decimal("0.25")))
        self.assertEqual(PartyLedgerEntry.objects.get().credit, Decimal("509"))

    def test_different_mrp_creates_distinct_batches(self):
        receive_purchase(**{**self.data, "lines": [self.line, replace(self.line, mrp=Decimal("101"))]})
        self.assertEqual(Batch.objects.count(), 2)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_composite_pack_unpacks_on_receipt_into_component_batch(self):
        from nmed.catalog.models import ProductComponent

        box = Product.unscoped_objects.create(
            tenant=self.tenant, name="Medicine Box", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), unit_label="Box", is_composite=True,
        )
        ProductComponent.unscoped_objects.create(
            tenant=self.tenant, parent=box, component=self.product, quantity=10,
        )
        box_line = PurchaseLine(
            product_id=box.pk, batch_number="ABC", expiry_date=date(2030, 8, 31),
            mrp=Decimal("1000"), quantity=2, free_quantity=0,
            rate=Decimal("500"), sale_rate=Decimal("600"), discount_pct=Decimal("0"),
            gst_rate=Decimal("12"),
        )
        invoice = receive_purchase(**{**self.data, "lines": [box_line]})
        batch = Batch.objects.get()
        self.assertEqual(batch.product_id, self.product.pk)
        self.assertEqual((batch.mrp, batch.sale_rate, batch.current_qty), (Decimal("100"), Decimal("60"), 20))
        self.assertEqual(batch.purchase_rate, Decimal("50"))
        item = invoice.items.get()
        self.assertEqual((item.qty, item.unpacked_qty), (2, 20))

    def test_multi_component_composite_cannot_be_purchased_directly(self):
        from nmed.catalog.models import ProductComponent

        other_std = Product.unscoped_objects.create(
            tenant=self.tenant, name="Other Item", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), unit_label="Bottle",
        )
        kit = Product.unscoped_objects.create(
            tenant=self.tenant, name="Combo Kit", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), is_composite=True,
        )
        ProductComponent.unscoped_objects.create(tenant=self.tenant, parent=kit, component=self.product, quantity=2)
        ProductComponent.unscoped_objects.create(tenant=self.tenant, parent=kit, component=other_std, quantity=1)
        with self.assertRaisesMessage(ValidationError, "only single-component packs can be purchased directly"):
            receive_purchase(**{**self.data, "lines": [replace(self.line, product_id=kit.pk)]})

    def test_conflicting_expiry_rolls_back_invoice_sequence_stock_and_ledger(self):
        receive_purchase(**self.data)
        with self.assertRaisesMessage(ValidationError, "An existing batch has a different expiry date."):
            receive_purchase(**{
                **self.data, "supplier_invoice_no": "SUP-2",
                "lines": [replace(self.line, expiry_date=date(2030, 8, 15))],
            })
        self.assertEqual(PurchaseInvoice.objects.count(), 1)
        self.assertEqual(InvoiceSequence.objects.get().last_number, 1)
        self.assertEqual(Batch.objects.get().current_qty, 11)
        self.assertEqual(PartyLedgerEntry.objects.count(), 1)

    def test_invalid_expiry_date_is_rejected(self):
        with self.assertRaisesMessage(ValidationError, "A valid expiry date is required."):
            receive_purchase(**{**self.data, "lines": [replace(self.line, expiry_date=None)]})
        self.assertFalse(PurchaseInvoice.objects.exists())

    def test_reject_duplicate_and_cross_tenant_product(self):
        receive_purchase(**self.data)
        with self.assertRaises(ValidationError):
            receive_purchase(**self.data)
        other = Tenant.objects.create(name="Other", address="Address", phone="2")
        mfr = Manufacturer.unscoped_objects.create(tenant=other, name="Other", short_code="O")
        product = Product.unscoped_objects.create(tenant=other, manufacturer=mfr, name="Other", gst_rate="12")
        with self.assertRaises(ValidationError):
            receive_purchase(**{
                **self.data, "supplier_invoice_no": "SUP-2",
                "lines": [replace(self.line, product_id=product.pk)],
            })
        self.assertEqual(PurchaseInvoice.objects.count(), 1)

    def test_financial_year_and_backdated_running_balances(self):
        receive_purchase(**self.data)
        earlier = receive_purchase(**{
            **self.data, "supplier_invoice_no": "SUP-2", "bill_date": date(2026, 4, 1),
        })
        with patch("nmed.purchasing.services.timezone.localdate", return_value=date(2027, 4, 1)):
            next_year = receive_purchase(**{
                **self.data, "supplier_invoice_no": "SUP-3", "bill_date": date(2027, 4, 1),
            })
        self.assertEqual(earlier.bill_number, "PUR-2026-27-0002")
        self.assertEqual(next_year.bill_number, "PUR-2027-28-0001")
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("-504"), Decimal("-1008"), Decimal("-1512")])

    def test_purchase_bill_date_rejects_future_and_closed_fy(self):
        today = timezone.localdate()
        with self.assertRaisesMessage(ValidationError, "future"):
            receive_purchase(**{**self.data, "bill_date": today + timedelta(days=1)})
        with self.assertRaisesMessage(ValidationError, "closed financial year"):
            receive_purchase(**{**self.data, "bill_date": date(2026, 3, 31)})
        self.assertFalse(PurchaseInvoice.objects.exists())


class PurchaseViewsTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, self.product, _ = purchase_fixtures()
        self.user = get_user_model().objects.create_user(
            username="operator", tenant=self.tenant, role="BILLING"
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", tenant=self.tenant, role="READONLY"
        )
        self.data = {
            "supplier": str(self.supplier.pk), "bill_date": "2026-11-28",
            "supplier_invoice_no": "SUP-1", "supplier_invoice_date": "2026-11-27",
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT", "freight": "0", "adjustment": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1", "lines-MAX_NUM_FORMS": "100",
            "lines-0-product": str(self.product.pk), "lines-0-batch_number": "ABC",
            "lines-0-expiry": "2030-08-31", "lines-0-mrp": "100", "lines-0-quantity": "10",
            "lines-0-free_quantity": "1", "lines-0-purchase_rate": "50",
            "lines-0-sale_rate": "60", "lines-0-discount_pct": "10", "lines-0-gst_rate": "12",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_operator_can_receive_and_view_purchase(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("purchase_create"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["formset"].total_form_count(), 1)
        self.assertContains(response, "Remove item")
        self.assertContains(response, "At least one item is required.")
        self.assertContains(response, 'data-unit-label="Strip"')
        self.assertContains(response, 'id="purchase-lines-table"')
        self.assertContains(response, 'class="entry-code-input"')
        self.assertContains(response, "data-short-code=")
        self.assertContains(response, "data-gst-rate=")
        self.assertNotContains(response, 'class="item-fieldset"')
        discount = response.context["formset"].forms[0]["discount_pct"]
        self.assertFalse(discount.field.required)
        self.assertNotIn("required", str(discount))
        gst_rate = response.context["formset"].forms[0]["gst_rate"]
        self.assertFalse(gst_rate.field.required)
        self.assertNotIn("required", str(gst_rate))
        response = self.client.post(reverse("purchase_create"), self.data)
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        self.assertContains(self.client.get(reverse("purchase_detail", args=[invoice.pk])), "Medicine")
        self.assertEqual(Batch.unscoped_objects.get().current_qty, 11)

    def test_product_and_quantity_fields_on_purchase_entry(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("purchase_create"))
        line = response.context["formset"].forms[0]
        self.assertEqual(line.fields["product"].label, "Select product")
        self.assertEqual(line.fields["quantity"].label, "Quantity")
        self.assertIn(self.product, line.fields["product"].queryset)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-expiry": "2030-08-31",
        })
        self.assertEqual(response.status_code, 302)

    def test_purchase_preserves_and_displays_exact_expiry_date(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-expiry": "2030-08-15",
        })
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        self.assertEqual(Batch.unscoped_objects.get().expiry_date, date(2030, 8, 15))
        self.assertEqual(PurchaseItem.unscoped_objects.get().expiry_date, date(2030, 8, 15))
        self.assertContains(self.client.get(reverse("purchase_detail", args=[invoice.pk])), "15/08/2030")
        self.assertContains(self.client.get(reverse("inventory_product", args=[self.product.pk])), "15/08/2030")
        self.assertContains(self.client.get(reverse("sales_create")), "15/08/2030")

    def test_purchase_prices_follow_through_to_sales(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-mrp": "100", "lines-0-sale_rate": "60",
        })
        self.assertEqual(response.status_code, 302)
        batch = Batch.unscoped_objects.get()
        self.assertEqual((batch.mrp, batch.sale_rate), (Decimal("100"), Decimal("60")))
        sales_form = self.client.get(reverse("sales_create"))
        self.assertContains(sales_form, 'data-sale-rate="60.0000"')
        self.assertContains(sales_form, "MRP: ₹100.00")

    def test_purchase_requires_at_least_one_item(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-TOTAL_FORMS": "0",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PurchaseInvoice.unscoped_objects.exists())

    def test_purchase_accepts_blank_discount_as_zero(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-discount_pct": "",
        })
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        item = PurchaseItem.unscoped_objects.get(invoice=invoice)
        self.assertEqual(item.discount_pct, Decimal("0"))

    def test_purchase_accepts_omitted_discount_as_zero(self):
        self.client.force_login(self.user)
        data = self.data.copy()
        data.pop("lines-0-discount_pct")
        response = self.client.post(reverse("purchase_create"), data)
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        item = PurchaseItem.unscoped_objects.get(invoice=invoice)
        self.assertEqual(item.discount_pct, Decimal("0"))

    def test_purchase_defaults_blank_gst_rate_from_product(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-gst_rate": "",
        })
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        item = PurchaseItem.unscoped_objects.get(invoice=invoice)
        self.assertEqual(item.gst_rate, self.product.gst_rate)

    def test_purchase_preserves_explicit_gst_rate(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "lines-0-gst_rate": "5",
        })
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        item = PurchaseItem.unscoped_objects.get(invoice=invoice)
        self.assertEqual(item.gst_rate, Decimal("5"))

    def test_purchase_displays_configured_unit_label(self):
        self.product.unit_label = "Capsule"
        self.product.save(update_fields=["unit_label"])
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), self.data)
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        item = PurchaseItem.unscoped_objects.get(invoice=invoice)
        self.assertEqual(item.billing_unit_label, "Capsule")
        self.assertContains(self.client.get(reverse("purchase_detail", args=[invoice.pk])), "Capsule")

    def test_reader_cannot_post_and_other_tenant_cannot_view(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("purchase_create"), self.data).status_code, 403)
        self.client.force_login(self.user)
        self.client.post(reverse("purchase_create"), self.data)
        invoice = PurchaseInvoice.unscoped_objects.get()
        other = Tenant.objects.create(name="Other", address="Address", phone="2")
        other_user = get_user_model().objects.create_user(username="other", tenant=other, role="ADMIN")
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(reverse("purchase_detail", args=[invoice.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("purchase_list")), invoice.bill_number)

    def test_invalid_line_does_not_post_anything(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {**self.data, "lines-0-expiry": "2030-02-30"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date.")
        self.assertFalse(PurchaseInvoice.unscoped_objects.exists())
        self.assertFalse(StockMovement.unscoped_objects.exists())

    def test_blank_extra_formset_rows_do_not_block_posting(self):
        self.client.force_login(self.user)
        data = {**self.data, "lines-TOTAL_FORMS": "3"}
        for index in (1, 2):
            data.update({
                f"lines-{index}-product": "", f"lines-{index}-batch_number": "", f"lines-{index}-expiry": "",
                f"lines-{index}-mrp": "", f"lines-{index}-purchase_rate": "", f"lines-{index}-sale_rate": "",
                f"lines-{index}-quantity": "", f"lines-{index}-free_quantity": "0",
                f"lines-{index}-discount_pct": "0", f"lines-{index}-gst_rate": "",
            })
        response = self.client.post(reverse("purchase_create"), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PurchaseInvoice.unscoped_objects.count(), 1)

    def test_inclusive_rate_selected_in_web_form(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("purchase_create"), {
            **self.data, "rate_inclusive": "on", "lines-0-quantity": "1",
            "lines-0-free_quantity": "0", "lines-0-purchase_rate": "112", "lines-0-discount_pct": "0",
        })
        invoice = PurchaseInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_detail", args=[invoice.pk]))
        self.assertTrue(invoice.purchase_rate_inclusive)
        self.assertEqual(invoice.net_amount, Decimal("112"))

    def test_duplicate_supplier_invoice_number_is_case_insensitive(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(reverse("purchase_create"), self.data).status_code, 302)
        response = self.client.post(
            reverse("purchase_create"), {**self.data, "supplier_invoice_no": "sup-1"}
        )
        self.assertContains(response, "already been received")
        self.assertEqual(PurchaseInvoice.unscoped_objects.count(), 1)


@skipUnlessDBFeature("has_select_for_update")
class PurchaseConcurrencyTests(TransactionTestCase):
    def test_simultaneous_receipts_preserve_stock_and_invoice_sequence(self):
        tenant, supplier, _, line = purchase_fixtures()
        barrier = Barrier(2)

        def receive(number):
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                return receive_purchase(
                    supplier_id=supplier.pk, bill_date=date(2026, 11, 28),
                    supplier_invoice_no=number, supplier_invoice_date=date(2026, 11, 28),
                    invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
                ).bill_number
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            numbers = list(executor.map(receive, ["A", "B"]))
        self.assertEqual(set(numbers), {"PUR-2026-27-0001", "PUR-2026-27-0002"})
        self.assertEqual(Batch.unscoped_objects.get().current_qty, 22)
        self.assertEqual(StockMovement.unscoped_objects.count(), 2)
