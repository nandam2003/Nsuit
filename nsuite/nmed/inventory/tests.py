from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.catalog.models import Manufacturer, Product, ProductComponent
from nmed.tenants.models import Tenant

from .models import Batch, StockMovement
from .services import receive_opening_stock


def make_product(tenant):
    manufacturer = Manufacturer.unscoped_objects.create(
        tenant=tenant, name="Manufacturer", short_code="MFR"
    )
    return Product.unscoped_objects.create(
        tenant=tenant, manufacturer=manufacturer, name="Medicine", gst_rate="12"
    )


class OpeningStockTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name="One", address="Address", phone="1", critical_expiry_days=5, short_expiry_days=20
        )
        self.other = Tenant.objects.create(name="Two", address="Address", phone="2")
        self.product = make_product(self.tenant)
        self.other_product = make_product(self.other)
        self.admin = get_user_model().objects.create_user(
            username="admin", role="ADMIN", tenant=self.tenant
        )
        self.reader = get_user_model().objects.create_user(
            username="reader", role="READONLY", tenant=self.tenant
        )
        self.data = {
            "submission_key": str(uuid4()),
            "product": str(self.product.pk), "batch_number": "ABC", "expiry": "2030-08-31",
            "mrp": "100", "purchase_rate": "2.50", "sale_rate": "3.50", "quantity": "10",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_inventory_lists_product_totals_and_details_for_own_tenant(self):
        today = timezone.localdate()
        for number, days, quantity, quarantine in (
            ("available", 100, 10, False),
            ("expired", -1, 7, False),
            ("quarantined", 100, 3, True),
            ("empty", 100, 0, False),
        ):
            Batch.unscoped_objects.create(
                tenant=self.tenant, product=self.product, batch_number=number,
                expiry_date=today + timedelta(days=days), mrp=Decimal("10"),
                purchase_rate=Decimal("1.25"), sale_rate=Decimal("2.50"),
                current_qty=quantity, quarantine=quarantine,
                quarantine_reason="Inspection" if quarantine else "",
            )
        Batch.unscoped_objects.create(
            tenant=self.other, product=self.other_product, batch_number="other",
            expiry_date=today, mrp=Decimal("10"), purchase_rate=Decimal("1"),
            sale_rate=Decimal("2"), current_qty=99,
        )
        self.client.force_login(self.reader)
        response = self.client.get(reverse("inventory_list"))
        products = list(response.context["products"])
        self.assertEqual([(p.pk, p.total_qty, p.batch_count) for p in products], [(self.product.pk, 20, 3)])
        self.assertContains(response, reverse("inventory_product", args=[self.product.pk]))
        self.assertNotContains(response, reverse("purchase_create"))
        self.assertNotContains(response, reverse("opening_stock"))

        response = self.client.get(reverse("inventory_product", args=[self.product.pk]))
        self.assertEqual(response.context["total_qty"], 20)
        self.assertEqual(
            [batch.batch_number for batch in response.context["batches"]],
            ["expired", "available", "quarantined"],
        )
        self.assertContains(response, "Inspection")
        self.assertContains(response, "1.2500")
        self.assertContains(response, "2.5000")
        self.assertNotContains(response, ">empty<")
        self.assertNotContains(response, ">other<")
        self.assertEqual(
            self.client.get(reverse("inventory_product", args=[self.other_product.pk])).status_code, 404
        )

    def test_inventory_zero_stock_search_and_stock_entry_permissions(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("inventory_list"), {"q": "medic"})
        product = response.context["products"].get()
        self.assertEqual((product.total_qty, product.batch_count), (0, 0))
        self.assertContains(response, reverse("opening_stock"))
        self.assertContains(response, reverse("purchase_create"))
        self.assertContains(
            self.client.get(reverse("inventory_product", args=[self.product.pk])), "No matching batches."
        )
        self.assertEqual(
            self.client.get(reverse("inventory_list"), {"q": "missing"}).context["products"].count(), 0
        )
        billing = get_user_model().objects.create_user(
            username="billing-inventory", role="BILLING", tenant=self.tenant
        )
        self.client.force_login(billing)
        response = self.client.get(reverse("inventory_list"))
        self.assertContains(response, reverse("purchase_create"))
        self.assertNotContains(response, reverse("opening_stock"))

    def test_product_batches_search_and_filters(self):
        today = timezone.localdate()
        for number, days, qty in (("LOT-A", -1, 10), ("LOT-B", 100, 5), ("LOT-C", -1, 0)):
            Batch.unscoped_objects.create(
                tenant=self.tenant, product=self.product, batch_number=number,
                expiry_date=today + timedelta(days=days), mrp=Decimal("10"),
                purchase_rate=Decimal("1"), sale_rate=Decimal("2"), current_qty=qty,
            )
        self.client.force_login(self.reader)
        url = reverse("inventory_product", args=[self.product.pk])
        response = self.client.get(url, {"q": "lot-a", "status": "expired"})
        self.assertEqual([batch.batch_number for batch in response.context["batches"]], ["LOT-A"])
        self.assertEqual(response.context["total_qty"], 15)
        self.assertContains(response, 'aria-label="Search batch"')
        self.assertContains(response, 'name="status" value="expired"')
        self.assertNotContains(response, "<th>Product</th>")
        html = response.content.decode()
        self.assertLess(html.index('aria-label="Search batch"'), html.index("</form>", html.index('aria-label="Search batch"')))
        self.assertLess(html.index("</form>", html.index('aria-label="Search batch"')), html.index("<table"))
        self.assertEqual(
            list(self.client.get(url, {"q": "missing"}).context["batches"]), []
        )
        all_products = self.client.get(reverse("inventory_list"), {"q": "Medicine"})
        self.assertEqual(len(all_products.context["stock_rows"]), 1)
        self.assertEqual(all_products.context["stock_rows"][0]["batch_count"], 2)
        # Old standalone /inventory/ batch list endpoint is removed
        self.assertEqual(self.client.get("/inventory/").status_code, 404)

    def test_opening_stock_creates_and_accumulates_with_movements(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(reverse("opening_stock"), self.data), reverse("inventory_list"))
        self.assertContains(self.client.post(reverse("opening_stock"), self.data), "already submitted")
        self.assertRedirects(
            self.client.post(reverse("opening_stock"), {**self.data, "submission_key": str(uuid4())}),
            reverse("inventory_list"),
        )
        batch = Batch.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual((batch.current_qty, batch.expiry_date), (20, date(2030, 8, 31)))
        self.assertEqual(list(StockMovement.unscoped_objects.values_list("qty_change", flat=True)), [10, 10])
        self.assertContains(self.client.get(reverse("inventory_list")), "ABC")

    def test_opening_stock_accepts_calendar_dates(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("opening_stock"))
        self.assertContains(response, 'Select product</label>')
        self.assertContains(response, 'function initProductSearch(select, codeInput, opts)')
        self.assertContains(response, 'type="date"', count=1)
        self.assertNotContains(response, 'name="expiry_calendar"')
        for number, expiry, expected in (
            ("full-date", "2030-12-12", date(2030, 12, 12)),
            ("leap-day", "2032-02-29", date(2032, 2, 29)),
        ):
            with self.subTest(number=number):
                response = self.client.post(reverse("opening_stock"), {
                    **self.data, "submission_key": str(uuid4()), "batch_number": number,
                    "expiry": expiry,
                })
                self.assertRedirects(response, reverse("inventory_list"))
                self.assertEqual(Batch.unscoped_objects.get(batch_number=number).expiry_date, expected)
        self.assertContains(self.client.get(reverse("inventory_product", args=[self.product.pk])), "12/12/2030")

    def test_opening_stock_rejects_invalid_or_missing_dates(self):
        self.client.force_login(self.admin)
        for expiry in ("2030-02-30", "0000-12-12", "", "08/30"):
            with self.subTest(expiry=expiry):
                response = self.client.post(reverse("opening_stock"), {
                    **self.data, "expiry": expiry,
                })
                self.assertTrue(response.context["form"].errors)
        self.assertFalse(Batch.unscoped_objects.exists())

    def test_batch_sale_rate_can_be_corrected(self):
        batch = Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.product, batch_number="ABC", expiry_date=date(2030, 8, 31),
            mrp=Decimal("100"), purchase_rate=Decimal("2"), sale_rate=Decimal("300"), current_qty=10,
        )
        operator = get_user_model().objects.create_user(
            username="operator", role="BILLING", tenant=self.tenant
        )
        self.client.force_login(operator)
        url = reverse("batch_sale_rate", args=[batch.pk])
        self.assertContains(self.client.get(reverse("inventory_product", args=[self.product.pk])), url)
        self.assertContains(self.client.get(url), "Medicine / ABC")
        self.assertRedirects(
            self.client.post(url, {"sale_rate": "6"}),
            reverse("inventory_product", args=[self.product.pk]),
        )
        batch.refresh_from_db()
        self.assertEqual((batch.sale_rate, batch.current_qty), (Decimal("6"), 10))
        sales = self.client.get(reverse("sales_create"))
        self.assertContains(sales, 'data-sale-rate="6.0000"')
        self.assertFalse(StockMovement.unscoped_objects.exists())

    def test_batch_sale_rate_is_tenant_scoped_and_validated(self):
        batch = Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.product, batch_number="ABC", expiry_date=date(2030, 8, 31),
            mrp=Decimal("100"), purchase_rate=Decimal("2"), sale_rate=Decimal("3"), current_qty=10,
        )
        other_batch = Batch.unscoped_objects.create(
            tenant=self.other, product=self.other_product, batch_number="OTHER", expiry_date=date(2030, 8, 31),
            mrp=Decimal("100"), purchase_rate=Decimal("2"), sale_rate=Decimal("3"), current_qty=10,
        )
        url = reverse("batch_sale_rate", args=[batch.pk])
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url, {"sale_rate": "10"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(
            self.client.post(reverse("batch_sale_rate", args=[other_batch.pk]), {
                "sale_rate": "10",
            }).status_code, 404,
        )
        response = self.client.post(url, {"sale_rate": "-1"})
        self.assertTrue(response.context["form"].errors)
        batch.refresh_from_db()
        self.assertEqual(batch.sale_rate, Decimal("3"))

    def test_opening_stock_rejects_composite_products(self):
        composite = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.product.manufacturer,
            name="Box", gst_rate="12", is_composite=True,
        )
        set_current_tenant(str(self.tenant.pk))
        with self.assertRaises(ValidationError):
            receive_opening_stock(
                submission_key=uuid4(),
                product_id=composite.pk, batch_number="ABC", expiry_date=date(2030, 8, 31),
                mrp=Decimal("100"), purchase_rate=Decimal("2.50"),
                sale_rate=Decimal("3.50"), quantity=10,
            )

    def test_reject_conflicting_batch_and_cross_tenant_product(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("opening_stock"), self.data)
        response = self.client.post(
            reverse("opening_stock"), {**self.data, "submission_key": str(uuid4()), "expiry": "2030-09-30"}
        )
        self.assertContains(response, "different expiry or rate")
        response = self.client.post(
            reverse("opening_stock"), {**self.data, "product": str(self.other_product.pk)}
        )
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(Batch.unscoped_objects.get().current_qty, 10)
        self.assertEqual(StockMovement.unscoped_objects.count(), 1)

    def test_invalid_input_and_role_denied(self):
        self.client.force_login(self.admin)
        for changes in ({"quantity": "0"}, {"expiry": "2030-13-01"}, {"expiry": "2030-02-30"}):
            response = self.client.post(reverse("opening_stock"), {**self.data, **changes})
            self.assertTrue(response.context["form"].errors)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("opening_stock"), self.data).status_code, 403)
        self.assertFalse(Batch.unscoped_objects.exists())

    def test_service_rejects_cross_tenant_product(self):
        set_current_tenant(str(self.tenant.pk))
        with self.assertRaises(ValidationError):
            receive_opening_stock(
                submission_key=uuid4(),
                product_id=self.other_product.pk, batch_number="ABC", expiry_date=date(2030, 8, 31),
                mrp=Decimal("100"), purchase_rate=Decimal("2.50"),
                sale_rate=Decimal("3.50"), quantity=10,
            )

    def test_expiry_status_uses_agency_thresholds(self):
        batch = Batch(
            tenant=self.tenant, product=self.product,
            expiry_date=timezone.localdate() + timedelta(days=10),
        )
        self.assertEqual(batch.expiry_status, "SHORT")
        batch.expiry_date = timezone.localdate() + timedelta(days=5)
        self.assertEqual(batch.expiry_status, "CRITICAL")

    def test_dashboard_counts_and_expiry_filters_are_tenant_scoped(self):
        today = timezone.localdate()
        self.product.min_stock_level = 25
        self.product.save()
        for number, days, quantity in [("expired", -1, 10), ("critical", 5, 10), ("short", 20, 10), ("empty", -1, 0)]:
            Batch.unscoped_objects.create(
                tenant=self.tenant, product=self.product, batch_number=number,
                expiry_date=today + timedelta(days=days), mrp=Decimal("10"),
                purchase_rate=Decimal("1"), sale_rate=Decimal("2"), current_qty=quantity,
            )
        Batch.unscoped_objects.create(
            tenant=self.other, product=self.other_product, batch_number="other",
            expiry_date=today - timedelta(days=1), mrp=Decimal("10"),
            purchase_rate=Decimal("1"), sale_rate=Decimal("2"), current_qty=20,
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(
            [response.context[key] for key in ("expired_count", "critical_count", "short_count", "low_stock_count")],
            [1, 1, 1, 1],
        )
        self.assertContains(response, f"{reverse('inventory_list')}?batch_status=expired")
        self.assertContains(response, f"{reverse('inventory_list')}?batch_status=critical")
        self.assertContains(response, f"{reverse('inventory_list')}?batch_status=short")
        self.assertContains(response, f"{reverse('inventory_list')}?stock=low_stock")
        response = self.client.get(reverse("inventory_list"), {"batch_status": "short"})
        self.assertEqual([r["product"].pk for r in response.context["stock_rows"]], [self.product.pk])
        self.assertNotContains(response, ">other<")
        self.assertEqual(self.client.get(reverse("inventory_list"), {"batch_status": "invalid"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("inventory_list"), {"stock": "invalid"}).status_code, 400)
        self.assertEqual(self.client.get("/inventory/?status=critical").status_code, 404)

    def test_dashboard_expiring_batches_windows_and_tenant_scope(self):
        today = timezone.localdate()
        for days in (-1, 0, 15, 16, 30, 31, 45, 46, 60, 61, 90, 91):
            Batch.unscoped_objects.create(
                tenant=self.tenant, product=self.product, batch_number=f"day-{days}",
                expiry_date=today + timedelta(days=days), mrp=Decimal("10"),
                purchase_rate=Decimal("1"), sale_rate=Decimal("2"), current_qty=10,
                quarantine=days == 15,
            )
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.product, batch_number="empty",
            expiry_date=today, mrp=Decimal("10"), purchase_rate=Decimal("1"),
            sale_rate=Decimal("2"), current_qty=0,
        )
        Batch.unscoped_objects.create(
            tenant=self.other, product=self.other_product, batch_number="other",
            expiry_date=today, mrp=Decimal("10"), purchase_rate=Decimal("1"),
            sale_rate=Decimal("2"), current_qty=10,
        )
        self.client.force_login(self.reader)
        for days in (15, 30, 45, 60, 90):
            with self.subTest(days=days):
                response = self.client.get(reverse("dashboard"), {"expiry_days": days})
                self.assertEqual(response.context["selected_expiry_days"], days)
                self.assertEqual(
                    [batch.batch_number for batch in response.context["expiring_batches"]],
                    [f"day-{day}" for day in (0, 15, 16, 30, 31, 45, 46, 60, 61, 90) if day <= days],
                )
                self.assertContains(response, f'value="{days}" selected')
                self.assertContains(response, "Quarantined")
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["selected_expiry_days"], 30)
        self.assertContains(response, "Products expiring soon")
        self.assertEqual(self.client.get(reverse("dashboard"), {"expiry_days": "invalid"}).status_code, 400)

    def test_dashboard_expiring_batches_empty_state(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "No batches expiring within 30 days.")

    def test_inventory_stock_and_batches_composite_kpis_and_filters(self):
        today = timezone.localdate()
        self.product.short_code = "PCT-650-ST"
        self.product.unit_label = "Strip"
        self.product.min_stock_level = 50
        self.product.save()

        box = Product.unscoped_objects.create(
            tenant=self.tenant,
            manufacturer=self.product.manufacturer,
            name="Medicine Box",
            short_code="PCT-650-BX",
            unit_label="Box",
            gst_rate="12",
            is_composite=True,
        )
        ProductComponent.unscoped_objects.create(
            tenant=self.tenant, parent=box, component=self.product, quantity=5
        )
        Batch.unscoped_objects.create(
            tenant=self.tenant,
            product=self.product,
            batch_number="BT-001",
            expiry_date=today + timedelta(days=120),
            mrp=Decimal("100"),
            purchase_rate=Decimal("100"),
            sale_rate=Decimal("120"),
            current_qty=22,
        )
        # Other tenant batch must not affect KPIs or list
        Batch.unscoped_objects.create(
            tenant=self.other,
            product=self.other_product,
            batch_number="BT-OTHER",
            expiry_date=today + timedelta(days=120),
            mrp=Decimal("500"),
            purchase_rate=Decimal("500"),
            sale_rate=Decimal("600"),
            current_qty=100,
        )

        self.client.force_login(self.admin)
        response = self.client.get(reverse("inventory_list"))
        self.assertEqual(response.context["total_stock_value"], Decimal("2200"))
        self.assertEqual(response.context["total_stock_value_display"], "₹2,200")
        rows = response.context["stock_rows"]
        self.assertEqual([r["product"].pk for r in rows], [self.product.pk, box.pk])
        self.assertFalse(rows[0]["is_composite"])
        self.assertTrue(rows[1]["is_composite"])
        self.assertTrue(rows[1]["is_tree_child"])
        self.assertEqual(rows[1]["sellable_qty"], 4)  # 22 // 5
        self.assertContains(response, "Base (Strip)")
        self.assertContains(response, "Composite (Box)")
        self.assertContains(response, "Add New Item")
        self.assertContains(response, "Composite Box (5 × Medicine)")
        self.assertContains(response, f"{reverse('opening_stock')}?product={self.product.pk}")
        self.assertContains(response, f"{reverse('inventory_list')}?batch_status=critical")
        self.assertContains(response, f"{reverse('inventory_list')}?batch_status=expired")
        self.assertContains(response, f"{reverse('inventory_list')}?stock=low_stock")
        self.assertNotContains(response, "/inventory/?status=")

        # Filters: type, stock, batch_status, search by SKU / batch
        only_comp = self.client.get(reverse("inventory_list"), {"type": "composite"})
        self.assertEqual([r["product"].pk for r in only_comp.context["stock_rows"]], [box.pk])

        only_single = self.client.get(reverse("inventory_list"), {"type": "single"})
        self.assertEqual([r["product"].pk for r in only_single.context["stock_rows"]], [self.product.pk])

        low_stock = self.client.get(reverse("inventory_list"), {"stock": "low_stock"})
        self.assertEqual([r["product"].pk for r in low_stock.context["stock_rows"]], [self.product.pk])
        self.assertContains(low_stock, "sb-kpi-card--active-rose")

        by_sku = self.client.get(reverse("inventory_list"), {"q": "PCT-650-BX"})
        self.assertEqual([r["product"].pk for r in by_sku.context["stock_rows"]], [box.pk])

        by_batch = self.client.get(reverse("inventory_list"), {"q": "BT-001"})
        self.assertEqual([r["product"].pk for r in by_batch.context["stock_rows"]], [self.product.pk])

        expired_only = self.client.get(reverse("inventory_list"), {"batch_status": "expired"})
        self.assertEqual(expired_only.context["stock_rows"], [])

        # Opening stock preselection ignores cross-tenant and composite products
        form_resp = self.client.get(reverse("opening_stock"), {"product": str(self.product.pk)})
        self.assertEqual(form_resp.context["form"].initial.get("product"), self.product.pk)
        other_resp = self.client.get(reverse("opening_stock"), {"product": str(self.other_product.pk)})
        self.assertNotIn("product", other_resp.context["form"].initial)
        comp_resp = self.client.get(reverse("opening_stock"), {"product": str(box.pk)})
        self.assertNotIn("product", comp_resp.context["form"].initial)

        # Reader does not see admin-only actions
        self.client.force_login(self.reader)
        reader_resp = self.client.get(reverse("inventory_list"))
        self.assertNotContains(reader_resp, "Add New Item")
        self.assertNotContains(reader_resp, reverse("opening_stock"))
        self.assertNotContains(reader_resp, reverse("product_update", args=[self.product.pk]))
        self.assertContains(reader_resp, "₹2,200")

    def test_inventory_indian_rupee_formatting(self):
        from .views import _format_inr

        self.assertEqual(_format_inr(Decimal("0")), "₹0")
        self.assertEqual(_format_inr(Decimal("999.4")), "₹999")
        self.assertEqual(_format_inr(Decimal("1250")), "₹1,250")
        self.assertEqual(_format_inr(Decimal("142500")), "₹1,42,500")
        self.assertEqual(_format_inr(Decimal("12345678.50")), "₹1,23,45,679")


@skipUnlessDBFeature("has_select_for_update")
class OpeningStockConcurrencyTests(TransactionTestCase):
    def test_concurrent_opening_entries_accumulate(self):
        tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        product = make_product(tenant)
        barrier = Barrier(2)

        def receive():
            close_old_connections()
            set_current_tenant(str(tenant.pk))
            try:
                barrier.wait(timeout=10)
                receive_opening_stock(
                    submission_key=uuid4(),
                    product_id=product.pk, batch_number="ABC", expiry_date=date(2030, 8, 31),
                    mrp=Decimal("100"), purchase_rate=Decimal("2.50"),
                    sale_rate=Decimal("3.50"), quantity=10,
                )
            finally:
                clear_tenant_context()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(receive) for _ in range(2)]
            for future in futures:
                future.result(timeout=30)
        self.assertEqual(Batch.unscoped_objects.get().current_qty, 20)
        self.assertEqual(StockMovement.unscoped_objects.count(), 2)


class InventorySuggestTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        self.other = Tenant.objects.create(name="Two", address="Address", phone="2")
        self.mfr = Manufacturer.unscoped_objects.create(
            tenant=self.tenant, name="Cipla", short_code="CIP"
        )
        self.other_mfr = Manufacturer.unscoped_objects.create(
            tenant=self.other, name="OtherCo", short_code="OTH"
        )
        self.para = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.mfr, name="Paracetamol 500mg",
            short_code="PARA", gst_rate="12",
        )
        self.amox = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.mfr, name="Amoxicillin 250mg",
            short_code="AMOX", gst_rate="12",
        )
        self.kit = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.mfr, name="Paracetamol Cold Kit",
            short_code="PKIT", gst_rate="12", is_composite=True,
        )
        ProductComponent.unscoped_objects.create(
            tenant=self.tenant, parent=self.kit, component=self.para, quantity=2
        )
        self.other_prod = Product.unscoped_objects.create(
            tenant=self.other, manufacturer=self.other_mfr, name="Paracetamol Secret",
            short_code="PARA", gst_rate="12",
        )
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.amox, batch_number="LOT-7788",
            expiry_date=timezone.localdate() + timedelta(days=90),
            mrp=Decimal("10"), purchase_rate=Decimal("5"), sale_rate=Decimal("8"),
            current_qty=25,
        )
        self.user = get_user_model().objects.create_user(
            username="suggest-user", role="READONLY", tenant=self.tenant
        )

    def tearDown(self):
        clear_tenant_context()

    def test_suggest_requires_login(self):
        resp = self.client.get(reverse("inventory_suggest"), {"q": "para"})
        self.assertEqual(resp.status_code, 302)

    def test_suggest_empty_query_returns_empty_list(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("inventory_suggest"), {"q": "   "})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"results": []})

    def test_suggest_ranks_exact_code_isolates_tenant_and_respects_type(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("inventory_suggest"), {"q": "para"})
        self.assertEqual(resp.status_code, 200)
        results = resp.json()["results"]
        self.assertEqual([r["name"] for r in results], ["Paracetamol 500mg", "Paracetamol Cold Kit"])

        resp_single = self.client.get(reverse("inventory_suggest"), {"q": "para", "type": "single"})
        self.assertEqual([r["name"] for r in resp_single.json()["results"]], ["Paracetamol 500mg"])

        resp_comp = self.client.get(reverse("inventory_suggest"), {"q": "para", "type": "composite"})
        self.assertEqual([r["name"] for r in resp_comp.json()["results"]], ["Paracetamol Cold Kit"])

    def test_suggest_matches_batch_number_and_includes_qty(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("inventory_suggest"), {"q": "7788"})
        self.assertEqual(resp.status_code, 200)
        results = resp.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["name"], "Amoxicillin 250mg")
        self.assertEqual(results[0]["matched_batch"], "LOT-7788")
        self.assertEqual(results[0]["total_qty"], 25)

    def test_product_list_renders_suggest_endpoint_and_combobox(self):
        self.client.force_login(self.user)
        resp = self.client.get(reverse("inventory_list"))
        self.assertContains(resp, reverse("inventory_suggest"))
        self.assertContains(resp, 'id="sb-search-menu"')
        self.assertContains(resp, 'role="combobox"')

    def test_expiry_counts_exclude_quarantined_batches_and_composite_low_stock(self):
        from .alerts import expiry_counts

        set_current_tenant(str(self.tenant.pk))
        today = timezone.localdate()
        self.kit.min_stock_level = 5
        self.kit.save()
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.para, batch_number="Q-EXP",
            expiry_date=today - timedelta(days=2), mrp=Decimal("10"),
            purchase_rate=Decimal("5"), sale_rate=Decimal("8"), current_qty=10, quarantine=True,
        )
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.para, batch_number="Q-CRIT",
            expiry_date=today + timedelta(days=5), mrp=Decimal("10"),
            purchase_rate=Decimal("5"), sale_rate=Decimal("8"), current_qty=10, quarantine=True,
        )
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=self.para, batch_number="Q-SHORT",
            expiry_date=today + timedelta(days=60), mrp=Decimal("10"),
            purchase_rate=Decimal("5"), sale_rate=Decimal("8"), current_qty=10, quarantine=True,
        )
        counts = expiry_counts(self.tenant, today=today)
        # Only the non-quarantined LOT-7788 batch from setUp (+90d) is counted;
        # the 3 quarantined batches and composite kit with min_stock_level=5 are excluded.
        self.assertEqual((counts.expired, counts.critical, counts.short, counts.low_stock), (0, 0, 1, 0))


class ReorderSuggestionsTests(TestCase):
    def setUp(self):
        from nmed.billing.test_services import sale_fixtures

        self.tenant, self.customer, self.product, self.batch, _ = sale_fixtures()
        self.other_tenant, _, self.other_product, _, _ = sale_fixtures()
        self.user = get_user_model().objects.create_user(
            username="inv-reader", role="READONLY", tenant=self.tenant
        )

    def tearDown(self):
        clear_tenant_context()

    def test_velocity_reorder_accounts_for_sales_free_qty_returns_and_min_level(self):
        from nmed.billing.models import SalesItem
        from nmed.billing.return_service import ReturnLine, post_sales_return
        from nmed.billing.services import SalesLine, post_sale
        from nmed.catalog.models import Product, ProductComponent

        from .reorder_service import reorder_suggestions

        set_current_tenant(str(self.tenant.pk))
        today = date(2026, 11, 30)
        # Sell 20 paid + 4 free = 24 units, then return 4 paid = 20 net sold over 30d
        with patch("nmed.billing.services.timezone.localdate", return_value=today):
            inv = post_sale(
                submission_key=uuid4(), customer_id=self.customer.pk, bill_date=today,
                invoice_type="TAX_INVOICE", payment_mode="CREDIT",
                lines=[SalesLine(product_id=self.product.pk, batch_id=self.batch.pk,
                                 quantity=20, free_quantity=4, rate=Decimal("50"), discount_pct=Decimal("0"))],
            )
        item = SalesItem.objects.get(invoice=inv)
        post_sales_return(
            submission_key=uuid4(), invoice_id=inv.pk, return_date=today,
            reason="Excess", lines=[ReturnLine(item.pk, 4, 0, False)],
        )
        # Batch went 50 -> 26 -> 30 sellable. Target for 60d cover = ceil(20/30 * 60) = 40 -> suggest 10.
        slow = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.product.manufacturer,
            name="Slow Min Stock", gst_rate="12", min_stock_level=15,
        )
        kit = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.product.manufacturer,
            name="Excluded Kit", gst_rate="12", is_composite=True, min_stock_level=50,
        )
        ProductComponent.unscoped_objects.create(
            tenant=self.tenant, parent=kit, component=self.product, quantity=2,
        )
        rows = reorder_suggestions(self.tenant.pk, lookback_days=30, cover_days=60, today=today)
        by_product = {row.product.pk: row for row in rows}
        self.assertNotIn(kit.pk, by_product)
        self.assertNotIn(self.other_product.pk, by_product)
        self.assertEqual(by_product[slow.pk].suggested_qty, 15)
        self.assertEqual(by_product[slow.pk].urgency, "CRITICAL")
        med = by_product[self.product.pk]
        self.assertEqual((med.sellable_qty, med.net_sold_qty, med.target_stock, med.suggested_qty), (30, 20, 40, 10))
        self.assertEqual(med.avg_daily_sales, Decimal("0.67"))
        self.assertEqual(med.days_of_cover, Decimal("45.00"))

        clear_tenant_context()
        self.client.force_login(self.user)
        with patch("nmed.inventory.reorder_service.timezone.localdate", return_value=today):
            resp = self.client.get(reverse("reorder_suggestions"), {"days": "30", "cover": "60"})
        self.assertContains(resp, "Medicine")
        self.assertContains(resp, "Slow Min Stock")
        self.assertNotContains(resp, "Excluded Kit")
        self.assertEqual(self.client.get(reverse("reorder_suggestions"), {"days": "999"}).status_code, 400)
