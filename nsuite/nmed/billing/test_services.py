import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from nsuite_core.context import clear_tenant_context, set_current_tenant
from pypdf import PdfReader

from nmed.catalog.models import Manufacturer, Product
from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import SalesInvoice, SalesItem
from .services import SalesLine, post_sale


def sale_fixtures():
    tenant = Tenant.objects.create(name="Agency", address="Address", phone="1", state_code="37")
    customer = Party.unscoped_objects.create(
        tenant=tenant, name="Customer", party_type=Party.PartyType.MEDICAL_SHOP,
        state_code="37", gstin="123456789012345",
    )
    manufacturer = Manufacturer.unscoped_objects.create(tenant=tenant, name="Brand", short_code="BR")
    product = Product.unscoped_objects.create(
        tenant=tenant, name="Medicine", manufacturer=manufacturer, gst_rate=Decimal("12"),
        unit_label="Strip",
    )
    batch = Batch.unscoped_objects.create(
        tenant=tenant, product=product, batch_number="ABC",
        expiry_date=timezone.localdate() + timedelta(days=100), mrp=Decimal("100"),
        purchase_rate=Decimal("30"), sale_rate=Decimal("60"), current_qty=50,
    )
    line = SalesLine(
        product_id=product.pk, batch_id=batch.pk, quantity=10, free_quantity=1,
        rate=Decimal("50"), discount_pct=Decimal("10"),
    )
    return tenant, customer, product, batch, line


class SalesServiceTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, self.product, self.batch, self.line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.data = {
            "submission_key": uuid4(),
            "customer_id": self.customer.pk, "bill_date": date(2026, 11, 28),
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT", "lines": [self.line],
        }

    def tearDown(self):
        clear_tenant_context()

    def test_post_snapshots_stock_tax_and_ledger(self):
        invoice = post_sale(**self.data)
        self.batch.refresh_from_db()
        item = SalesItem.objects.get()
        self.assertEqual(invoice.bill_number, "INV-2026-27-0001")
        self.assertEqual((invoice.gross_amount, invoice.total_discount, invoice.net_amount),
                         (Decimal("500"), Decimal("50"), Decimal("504")))
        self.assertEqual((invoice.cgst_amount, invoice.sgst_amount), (Decimal("27"), Decimal("27")))
        self.assertEqual((self.batch.current_qty, item.unpacked_qty, item.unpacked_free_qty), (39, 10, 1))
        self.assertEqual(StockMovement.objects.get().qty_change, -11)
        ledger = PartyLedgerEntry.objects.get()
        self.assertEqual((ledger.debit, ledger.credit, ledger.running_balance),
                         (Decimal("504"), Decimal("0"), Decimal("504")))
        self.customer.name = "Renamed"
        self.customer.save()
        self.product.name = "Renamed medicine"
        self.product.save()
        invoice.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(invoice.customer_snapshot["name"], "Customer")
        self.assertEqual(item.product_name, "Medicine")

    def test_bill_discount_allocated_before_tax_and_cash_settles(self):
        invoice = post_sale(**{
            **self.data, "payment_mode": "CASH", "bill_discount_pct": Decimal("10"),
            "lines": [self.line, replace(self.line, quantity=1, free_quantity=0)],
        })
        self.assertEqual(invoice.bill_discount_amount, Decimal("49.50"))
        self.assertEqual(invoice.taxable_amount, Decimal("445.50"))
        self.assertEqual(sum(SalesItem.objects.values_list("taxable_value", flat=True)), Decimal("445.50"))
        self.assertEqual(invoice.net_amount, Decimal("499"))
        self.assertEqual(list(PartyLedgerEntry.objects.values_list("running_balance", flat=True)),
                         [Decimal("499"), Decimal("0")])
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 38)

    def test_reject_oversell_even_for_repeated_batch_and_roll_back(self):
        with self.assertRaises(ValidationError):
            post_sale(**{**self.data, "lines": [replace(self.line, quantity=25), replace(self.line, quantity=25)]})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 50)
        self.assertFalse(SalesInvoice.objects.exists())
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(InvoiceSequence.objects.exists())

    def test_reject_expired_quarantined_and_other_tenant_batch(self):
        for field, value in (("expiry_date", timezone.localdate() - timedelta(days=1)), ("quarantine", True)):
            old = getattr(self.batch, field)
            setattr(self.batch, field, value)
            self.batch.save()
            with self.assertRaises(ValidationError):
                post_sale(**self.data)
            setattr(self.batch, field, old)
            self.batch.save()
        other_tenant, _, _, other_batch, _ = sale_fixtures()
        with self.assertRaises(ValidationError):
            post_sale(**{**self.data, "lines": [replace(self.line, batch_id=other_batch.pk)]})
        self.assertFalse(SalesInvoice.objects.exists())

    def test_interstate_and_bill_of_supply(self):
        self.customer.state_code = "33"
        self.customer.save()
        invoice = post_sale(**self.data)
        self.assertEqual((invoice.igst_amount, invoice.cgst_amount), (Decimal("54"), Decimal("0")))
        supply = post_sale(**{**self.data, "submission_key": uuid4(), "invoice_type": "BILL_OF_SUPPLY"})
        self.assertEqual((supply.net_amount, supply.igst_amount), (Decimal("450"), Decimal("0")))

    def test_repeated_submission_does_not_duplicate_sale(self):
        post_sale(**self.data)
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            post_sale(**self.data)
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 39)
        self.assertEqual(SalesInvoice.objects.count(), 1)
        self.assertEqual(PartyLedgerEntry.objects.count(), 1)

    def test_single_component_composite_pack_deducts_from_selected_component_batch(self):
        from nmed.catalog.models import ProductComponent

        box = Product.unscoped_objects.create(
            tenant=self.tenant, name="Medicine Box", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), unit_label="Box", is_composite=True,
        )
        ProductComponent.unscoped_objects.create(
            tenant=self.tenant, parent=box, component=self.product, quantity=10,
        )
        box_line = SalesLine(
            product_id=box.pk, batch_id=self.batch.pk, quantity=2, free_quantity=0,
            rate=Decimal("600"), discount_pct=Decimal("0"),
        )
        invoice = post_sale(**{**self.data, "lines": [box_line]})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 30)
        item = invoice.items.get()
        self.assertEqual((item.product_name, item.qty, item.unpacked_qty), ("Medicine Box", 2, 20))
        self.assertEqual(item.consumptions.get().qty_deducted, 20)

    def test_multi_component_composite_kit_deducts_fefo_across_components(self):
        from nmed.catalog.models import ProductComponent

        syrup = Product.unscoped_objects.create(
            tenant=self.tenant, name="Syrup", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), unit_label="Bottle",
        )
        syrup_batch = Batch.unscoped_objects.create(
            tenant=self.tenant, product=syrup, batch_number="SYR1",
            expiry_date=timezone.localdate() + timedelta(days=60), mrp=Decimal("80"),
            purchase_rate=Decimal("40"), sale_rate=Decimal("60"), current_qty=10,
        )
        kit = Product.unscoped_objects.create(
            tenant=self.tenant, name="Combo Kit", manufacturer=self.product.manufacturer,
            gst_rate=Decimal("12"), unit_label="Kit", is_composite=True,
        )
        ProductComponent.unscoped_objects.create(tenant=self.tenant, parent=kit, component=self.product, quantity=2)
        ProductComponent.unscoped_objects.create(tenant=self.tenant, parent=kit, component=syrup, quantity=1)
        kit_line = SalesLine(
            product_id=kit.pk, batch_id=None, quantity=3, free_quantity=0,
            rate=Decimal("180"), discount_pct=Decimal("0"),
        )
        invoice = post_sale(**{**self.data, "lines": [kit_line]})
        self.batch.refresh_from_db()
        syrup_batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 44)
        self.assertEqual(syrup_batch.current_qty, 7)
        item = invoice.items.get()
        self.assertEqual(item.consumptions.count(), 2)

    def test_bill_date_blocks_future_closed_fy_and_backward_sequence(self):
        today = timezone.localdate()
        with self.assertRaisesMessage(ValidationError, "future"):
            post_sale(**{**self.data, "bill_date": today + timedelta(days=1)})
        with self.assertRaisesMessage(ValidationError, "closed financial year"):
            post_sale(**{**self.data, "bill_date": date(2026, 3, 31)})
        post_sale(**{**self.data, "bill_date": date(2026, 11, 28)})
        with self.assertRaisesMessage(ValidationError, "earlier than the latest finalised invoice date"):
            post_sale(**{**self.data, "submission_key": uuid4(), "bill_date": date(2026, 11, 27)})
        self.assertEqual(SalesInvoice.objects.count(), 1)
        self.assertEqual(InvoiceSequence.objects.get().last_number, 1)

    def test_optional_hard_credit_limit_enforcement(self):
        self.customer.credit_limit = Decimal("100.00")
        self.customer.save()
        self.tenant.enforce_credit_limit = True
        self.tenant.save()
        with self.assertRaisesMessage(ValidationError, "Credit limit exceeded"):
            post_sale(**self.data)
        self.assertFalse(SalesInvoice.objects.exists())
        self.assertFalse(InvoiceSequence.objects.exists())
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 50)
        # Cash sale is still permitted even when credit limit is enforced
        cash_inv = post_sale(**{**self.data, "submission_key": uuid4(), "payment_mode": "CASH"})
        self.assertEqual(cash_inv.payment_mode, "CASH")


class SalesViewsTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, self.batch, _ = sale_fixtures()
        self.user = get_user_model().objects.create_user(
            username="operator", tenant=self.tenant, role="BILLING"
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", tenant=self.tenant, role="READONLY"
        )
        self.data = {
            "submission_key": str(uuid4()),
            "customer": str(self.customer.pk), "bill_date": "2026-11-28",
            "invoice_type": "TAX_INVOICE", "payment_mode": "CREDIT",
            "bill_discount_pct": "0", "freight": "0", "adjustment": "0",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1", "lines-MAX_NUM_FORMS": "100",
            "lines-0-product": str(self.batch.product_id),
            "lines-0-batch": str(self.batch.pk), "lines-0-quantity": "10",
            "lines-0-free_quantity": "1", "lines-0-rate": "50", "lines-0-discount_pct": "10",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_sales_form_starts_with_one_item(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("sales_create"))
        self.assertEqual(response.context["formset"].total_form_count(), 1)
        self.assertContains(response, 'data-unit-label="Strip"')
        self.assertContains(response, 'data-pack-display=')
        self.assertContains(response, 'id="sales-lines-table"')
        self.assertContains(response, 'class="entry-code-input"')
        self.assertContains(response, "data-short-code=")
        self.assertContains(response, 'class="nsb-meta-card"')
        self.assertContains(response, 'id="nsb-stock-callout"')
        self.assertContains(response, "Add Medicine / Box")
        self.assertContains(response, "Generate &amp; Print Bill")
        self.assertNotContains(response, 'class="item-fieldset"')

    def test_bill_number_preview_and_generate_print_redirect(self):
        self.client.force_login(self.user)
        first = self.client.get(reverse("sales_create"))
        self.assertFalse(InvoiceSequence.objects.exists())
        preview_no = first.context["next_bill_number"]
        self.assertContains(first, preview_no)
        self.assertTrue(preview_no.endswith("-0001"))

        response = self.client.post(reverse("sales_create"), {**self.data, "intent": "print"})
        invoice = SalesInvoice.unscoped_objects.get()
        self.assertRedirects(response, f"{reverse('sales_detail', args=[invoice.pk])}?print=1")
        detail = self.client.get(f"{reverse('sales_detail', args=[invoice.pk])}?print=1")
        self.assertContains(detail, f"Sales bill {invoice.bill_number} generated.")
        self.assertContains(detail, reverse("sales_print", args=[invoice.pk]))
        self.assertContains(detail, reverse("sales_pdf", args=[invoice.pk]))

        second = self.client.get(reverse("sales_create"))
        self.assertTrue(second.context["next_bill_number"].endswith("-0002"))

    def test_product_choices_and_batch_product_metadata(self):
        self.client.force_login(self.user)
        other = Product.unscoped_objects.create(
            tenant=self.tenant, name="No stock", manufacturer=self.batch.product.manufacturer,
            gst_rate=Decimal("12"),
        )
        response = self.client.get(reverse("sales_create"))
        line = response.context["formset"].forms[0]
        self.assertIn(other, line.fields["product"].queryset)
        self.assertContains(response, f'data-product-id="{self.batch.product_id}"')
        self.assertEqual(line.fields["quantity"].label, "Quantity")
        self.assertNotContains(response, "Search product or batch")

    def test_batch_options_show_batch_mrp_and_full_expiry(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("sales_create"))
        batch_widget = str(response.context["formset"].forms[0]["batch"])
        self.assertIn(
            f">ABC [MRP: ₹100.00] (EXP: {self.batch.expiry_date:%d/%m/%Y})</option>",
            batch_widget,
        )
        self.assertIn('data-sale-rate="60.0000"', batch_widget)
        self.assertIn(f'data-product-id="{self.batch.product_id}"', batch_widget)
        self.assertIn('data-available-stock="50"', batch_widget)
        self.assertIn('data-unit-label="Strip"', batch_widget)

    def test_selected_product_must_match_batch(self):
        self.client.force_login(self.user)
        other = Product.unscoped_objects.create(
            tenant=self.tenant, name="Other", manufacturer=self.batch.product.manufacturer,
            gst_rate=Decimal("12"),
        )
        response = self.client.post(reverse("sales_create"), {**self.data, "lines-0-product": str(other.pk)})
        self.assertContains(response, "Select a batch for the selected product.")
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_sale_requires_at_least_one_item(self):
        self.client.force_login(self.user)
        data = {**self.data, "lines-TOTAL_FORMS": "0"}
        self.assertEqual(self.client.post(reverse("sales_preview"), data).status_code, 400)
        response = self.client.post(reverse("sales_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_operator_posts_invoice_and_reads_snapshot(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("sales_create")), "ABC")
        response = self.client.post(reverse("sales_create"), self.data)
        invoice = SalesInvoice.unscoped_objects.get()
        self.assertRedirects(response, reverse("sales_detail", args=[invoice.pk]))
        detail = self.client.get(reverse("sales_detail", args=[invoice.pk]))
        self.assertContains(detail, "Customer")
        self.assertContains(detail, "Medicine")
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 39)
        printed = self.client.get(reverse("sales_print", args=[invoice.pk]))
        for value in ("Agency", "Customer", "Medicine", "Dis Qty", "504.00", "Authorised Signatory"):
            self.assertContains(printed, value)
        with patch("nmed.billing.pdf_service.render_invoice_pdf", return_value=b"%PDF-1.7\n") as renderer:
            response = self.client.get(reverse("sales_pdf", args=[invoice.pk]))
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["Content-Disposition"], f'inline; filename="{invoice.bill_number}.pdf"')
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.assertIn("Medicine", renderer.call_args.args[0])

    def test_pdf_dependency_failure_is_reported(self):
        self.client.force_login(self.user)
        self.client.post(reverse("sales_create"), self.data)
        invoice = SalesInvoice.unscoped_objects.get()
        with patch("nmed.billing.pdf_service.render_invoice_pdf", side_effect=OSError("missing native library")):
            with self.assertLogs("nmed.billing.pdf_service", level="ERROR"):
                response = self.client.get(reverse("sales_pdf", args=[invoice.pk]))
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "PDF renderer unavailable", status_code=503)

    @skipUnless(
        os.environ.get("NSUITE_TEST_PDF") == "1"
        or (
            sys.platform == "win32"
            and (Path(sys.prefix) / "Tools" / "weasyprint" / "onedir" / "weasyprint" / "_internal").is_dir()
        ),
        "Local standalone WeasyPrint DLLs are not installed.",
    )
    def test_real_pdf_renderer(self):
        self.client.force_login(self.user)
        self.client.post(reverse("sales_create"), self.data)
        invoice = SalesInvoice.unscoped_objects.get()
        response = self.client.get(reverse("sales_pdf", args=[invoice.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.assertGreater(len(response.content), 1000)
        document = PdfReader(BytesIO(response.content))
        self.assertEqual(len(document.pages), 1)
        page = document.pages[0]
        self.assertAlmostEqual(float(page.mediabox.width), 595.28, delta=1)
        self.assertAlmostEqual(float(page.mediabox.height), 419.53, delta=1)
        text = page.extract_text()
        for expected in ("Agency", "Customer", "Medicine", "ABC", "504.00", "Authorised Signatory"):
            self.assertIn(expected, text)

    @skipUnless(
        os.environ.get("NSUITE_TEST_PDF") == "1"
        or (
            sys.platform == "win32"
            and (Path(sys.prefix) / "Tools" / "weasyprint" / "onedir" / "weasyprint" / "_internal").is_dir()
        ),
        "Local standalone WeasyPrint DLLs are not installed.",
    )
    def test_multi_page_pdf_includes_every_line(self):
        set_current_tenant(str(self.tenant.pk))
        try:
            line = SalesLine(
                product_id=self.batch.product_id, batch_id=self.batch.pk, quantity=1, free_quantity=0,
                rate=Decimal("10"), discount_pct=Decimal("0"),
            )
            invoice = post_sale(
                submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
                invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line] * 25,
            )
        finally:
            clear_tenant_context()
        self.client.force_login(self.user)
        response = self.client.get(reverse("sales_pdf", args=[invoice.pk]))
        self.assertEqual(response.status_code, 200)
        document = PdfReader(BytesIO(response.content))
        self.assertGreater(len(document.pages), 1)
        text = "\n".join(page.extract_text() for page in document.pages)
        self.assertEqual(text.count("Medicine"), 25)
        self.assertIn("NET AMOUNT", text)

    def test_reject_insufficient_stock_and_unauthorized_post(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("sales_create"), self.data).status_code, 403)
        self.client.force_login(self.user)
        response = self.client.post(reverse("sales_create"), {**self.data, "lines-0-quantity": "100"})
        self.assertContains(response, "Insufficient stock")
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_blank_extra_formset_rows_do_not_block_posting(self):
        self.client.force_login(self.user)
        data = {**self.data, "lines-TOTAL_FORMS": "3"}
        for index in (1, 2):
            data.update({
                f"lines-{index}-product": "", f"lines-{index}-batch": "", f"lines-{index}-quantity": "",
                f"lines-{index}-free_quantity": "0", f"lines-{index}-rate": "",
                f"lines-{index}-discount_pct": "0",
            })
        response = self.client.post(reverse("sales_create"), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SalesInvoice.unscoped_objects.count(), 1)

    def test_preview_matches_final_invoice_without_mutating_stock(self):
        self.client.force_login(self.user)
        data = {**self.data, "bill_discount_pct": "10", "freight": "5", "adjustment": "-0.25"}
        response = self.client.post(reverse("sales_preview"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "gross": "500.00", "discount": "95.00", "taxable": "405.00",
            "cgst": "24.30", "sgst": "24.30", "igst": "0.00", "round_off": "-0.35", "net": "458.00",
            "current_balance": "0.00", "projected_balance": "458.00",
            "credit_limit": "0.00", "credit_limit_exceeded": False, "credit_limit_blocked": False,
        })
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 50)
        self.assertFalse(SalesInvoice.unscoped_objects.exists())
        self.assertEqual(self.client.post(reverse("sales_create"), data).status_code, 302)
        invoice = SalesInvoice.unscoped_objects.get()
        self.assertEqual(invoice.net_amount, Decimal("458"))
        self.assertEqual(invoice.round_off, Decimal("-0.35"))

    def test_preview_reports_invalid_or_insufficient_stock(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("sales_preview"), self.data).status_code, 403)
        self.client.force_login(self.user)
        response = self.client.post(reverse("sales_preview"), {**self.data, "lines-0-quantity": "100"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Insufficient stock", response.json()["detail"])
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_preview_warns_for_credit_limit_without_blocking_sale(self):
        self.customer.credit_limit = Decimal("100")
        self.customer.save()
        self.client.force_login(self.user)
        preview = self.client.post(reverse("sales_preview"), self.data)
        self.assertTrue(preview.json()["credit_limit_exceeded"])
        self.assertFalse(preview.json()["credit_limit_blocked"])
        self.assertEqual(preview.json()["projected_balance"], "504.00")
        self.assertEqual(self.client.post(reverse("sales_create"), self.data).status_code, 302)

    def test_preview_flags_credit_limit_blocked_when_enforced(self):
        self.customer.credit_limit = Decimal("100")
        self.customer.save()
        self.tenant.enforce_credit_limit = True
        self.tenant.save()
        self.client.force_login(self.user)
        preview = self.client.post(reverse("sales_preview"), self.data)
        self.assertTrue(preview.json()["credit_limit_exceeded"])
        self.assertTrue(preview.json()["credit_limit_blocked"])
        blocked = self.client.post(reverse("sales_create"), self.data)
        self.assertContains(blocked, "Credit limit exceeded")
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_cash_preview_does_not_add_invoice_to_credit_balance(self):
        self.customer.credit_limit = Decimal("100")
        self.customer.save()
        self.client.force_login(self.user)
        preview = self.client.post(reverse("sales_preview"), {**self.data, "payment_mode": "CASH"})
        self.assertFalse(preview.json()["credit_limit_exceeded"])
        self.assertEqual(preview.json()["projected_balance"], "0.00")

    def test_batches_are_fefo_and_isolated(self):
        later = Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.batch.product, batch_number="LATER",
            expiry_date=self.batch.expiry_date + timedelta(days=10), mrp=Decimal("101"),
            purchase_rate=Decimal("3"), sale_rate=Decimal("6"), current_qty=1,
        )
        other_tenant, _, _, other_batch, _ = sale_fixtures()
        self.client.force_login(self.user)
        response = self.client.get(reverse("sales_create"))
        options = list(response.context["formset"].forms[0].fields["batch"].queryset)
        self.assertEqual([batch.pk for batch in options], [self.batch.pk, later.pk])
        response = self.client.post(reverse("sales_create"), {**self.data, "lines-0-batch": str(other_batch.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SalesInvoice.unscoped_objects.exists())

    def test_customer_picker_shows_balance_limit_and_licence_status(self):
        self.customer.credit_limit = Decimal("100")
        self.customer.save()
        PartyLedgerEntry.unscoped_objects.create(
            tenant=self.tenant, party=self.customer, entry_date=timezone.localdate(), entry_type="SALE", debit="125"
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("sales_create"))
        self.assertContains(response, "balance 125.00")
        self.assertContains(response, "limit reached")
        self.assertContains(response, "DL incomplete")
        self.assertContains(response, 'data-sale-rate="60.0000"')
        self.assertContains(response, 'data-unit-label="Strip"')

    def test_other_agency_cannot_view_or_print_invoice(self):
        self.client.force_login(self.user)
        self.client.post(reverse("sales_create"), self.data)
        invoice = SalesInvoice.unscoped_objects.get()
        other = Tenant.objects.create(name="Other", address="Address", phone="2")
        user = get_user_model().objects.create_user(username="other", tenant=other, role="ADMIN")
        self.client.force_login(user)
        for name in ("sales_detail", "sales_print", "sales_pdf"):
            self.assertEqual(self.client.get(reverse(name, args=[invoice.pk])).status_code, 404)

    def test_sales_list_paginates_while_keeping_full_summary_totals(self):
        set_current_tenant(str(self.tenant.pk))
        try:
            self.batch.current_qty = 100
            self.batch.save()
            one_unit = SalesLine(
                product_id=self.batch.product_id, batch_id=self.batch.pk,
                quantity=1, free_quantity=0, rate=Decimal("50"), discount_pct=Decimal("0"),
            )
            for _ in range(52):
                post_sale(
                    submission_key=uuid4(), customer_id=self.customer.pk,
                    bill_date=date(2026, 11, 28), invoice_type="TAX_INVOICE",
                    payment_mode="CREDIT", lines=[one_unit],
                )
        finally:
            clear_tenant_context()
        self.client.force_login(self.user)
        page1 = self.client.get(reverse("sales_list"))
        self.assertTrue(page1.context["is_paginated"])
        self.assertEqual(len(page1.context["invoices"]), 50)
        self.assertEqual(page1.context["status_counts"]["all"], 52)
        self.assertEqual(page1.context["summary_total_billed"], Decimal("56.00") * 52)
        self.assertContains(page1, "Page 1 of 2")
        page2 = self.client.get(reverse("sales_list"), {"page": "2"})
        self.assertEqual(len(page2.context["invoices"]), 2)
        self.assertContains(page2, "Page 2 of 2")


@skipUnlessDBFeature("has_select_for_update")
class SalesConcurrencyTests(TransactionTestCase):
    def test_concurrent_sales_cannot_oversell(self):
        tenant, customer, _, batch, line = sale_fixtures()
        batch.current_qty = 11
        batch.save()
        barrier = Barrier(2)

        def post():
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                try:
                    post_sale(submission_key=uuid4(), customer_id=customer.pk, bill_date=date(2026, 11, 28),
                              invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line])
                    return "posted"
                except ValidationError:
                    return "rejected"
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: post(), range(2)))
        self.assertCountEqual(results, ["posted", "rejected"])
        batch.refresh_from_db()
        self.assertEqual(batch.current_qty, 0)
        self.assertEqual(SalesInvoice.unscoped_objects.count(), 1)
