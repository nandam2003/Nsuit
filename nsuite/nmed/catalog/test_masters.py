from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.inventory.models import Batch
from nmed.inventory.services import receive_opening_stock
from nmed.tenants.models import Tenant

from .models import HsnCode, Manufacturer, Product
from .views import ProductUpdateView


class CatalogMasterTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        self.other_tenant = Tenant.objects.create(name="Two", address="Address", phone="2")
        self.admin = get_user_model().objects.create_user(username="admin", role="ADMIN", tenant=self.tenant)
        self.billing = get_user_model().objects.create_user(username="billing", role="BILLING", tenant=self.tenant)
        self.manufacturer = Manufacturer.unscoped_objects.create(
            tenant=self.tenant, name="Local manufacturer", short_code="LOCAL"
        )
        self.other_manufacturer = Manufacturer.unscoped_objects.create(
            tenant=self.other_tenant, name="Other manufacturer", short_code="OTHER"
        )
        self.other_hsn = HsnCode.unscoped_objects.create(
            tenant=self.other_tenant, code="1234", description="Other", gst_rate="12"
        )
        self.product_data = {
            "name": "Medicine", "manufacturer": str(self.manufacturer.pk), "gst_rate": "12",
            "schedule_type": "GENERAL", "unit_label": "Strip", "pack_display": "10's",
            "min_stock_level": "0", "is_active": "on",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_create_and_search_products_and_hsn(self):
        self.client.force_login(self.admin)
        self.assertRedirects(
            self.client.post(reverse("hsn_create"), {"code": "1234", "description": "Medicine", "gst_rate": "12"}),
            reverse("hsn_list"),
        )
        hsn = HsnCode.unscoped_objects.get(tenant=self.tenant, code="1234")
        data = {**self.product_data, "hsn": str(hsn.pk)}
        self.assertRedirects(self.client.post(reverse("product_create"), data), reverse("inventory_list"))
        self.assertContains(self.client.get(reverse("inventory_list"), {"q": "LOCAL"}), "Medicine")
        self.assertNotContains(self.client.get(reverse("inventory_list"), {"q": "absent"}), "Medicine")
        product = Product.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual(product.hsn_id, hsn.pk)
        self.assertRedirects(
            self.client.post(reverse("product_update", args=[product.pk]), {**data, "name": "Changed"}),
            reverse("inventory_list"),
        )
        product.refresh_from_db()
        self.assertEqual(product.name, "Changed")
        self.assertEqual(self.client.get("/catalog/products/").status_code, 404)

    def test_product_unit_label_optional_and_composite_components_render_nested(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("product_create"),
            {**self.product_data, "name": "Para 650 Strip", "unit_label": ""},
        )
        self.assertRedirects(response, reverse("inventory_list"))
        strip = Product.unscoped_objects.get(tenant=self.tenant, name="Para 650 Strip")
        self.assertEqual(strip.unit_label, "")
        self.assertEqual(strip.display_unit, "Unit")

        box_data = {
            **self.product_data,
            "name": "Para 650 Box",
            "unit_label": "Box",
            "is_composite": "on",
            "components-TOTAL_FORMS": "1",
            "components-INITIAL_FORMS": "0",
            "components-MIN_NUM_FORMS": "0",
            "components-MAX_NUM_FORMS": "1000",
            "components-0-component": str(strip.pk),
            "components-0-quantity": "10",
        }
        self.assertRedirects(self.client.post(reverse("product_create"), box_data), reverse("inventory_list"))
        box = Product.unscoped_objects.get(tenant=self.tenant, name="Para 650 Box")
        from .models import ProductComponent

        self.assertTrue(box.is_composite)
        self.assertEqual(ProductComponent.unscoped_objects.filter(parent=box).count(), 1)
        list_resp = self.client.get(reverse("inventory_list"))
        self.assertContains(list_resp, "Composite")
        self.assertContains(list_resp, "Composite Box (10 × Para 650 Strip)")

    def test_reject_cross_tenant_relations_and_invalid_tax(self):
        self.client.force_login(self.admin)
        for data in [
            {**self.product_data, "manufacturer": str(self.other_manufacturer.pk)},
            {**self.product_data, "hsn": str(self.other_hsn.pk)},
            {**self.product_data, "gst_rate": "101"},
        ]:
            response = self.client.post(reverse("product_create"), data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
        self.assertFalse(Product.unscoped_objects.exists())

    def test_duplicate_hsn_and_role_authorization(self):
        HsnCode.unscoped_objects.create(tenant=self.tenant, code="1234", description="Existing", gst_rate="12")
        self.client.force_login(self.admin)
        response = self.client.post(reverse("hsn_create"), {"code": "1234", "description": "Dup", "gst_rate": "12"})
        self.assertContains(response, "This HSN code is already in use.")
        self.client.force_login(self.billing)
        self.assertEqual(self.client.post(reverse("product_create"), self.product_data).status_code, 403)
        self.assertFalse(Product.unscoped_objects.exists())

    def test_explicit_zero_gst_does_not_fall_back_to_hsn_rate(self):
        hsn = HsnCode.unscoped_objects.create(
            tenant=self.tenant, code="1234", description="Taxed HSN", gst_rate="12"
        )
        product = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.manufacturer, hsn=hsn, name="Exempt", gst_rate=0
        )
        self.assertEqual(product.effective_gst_rate, 0)

    def test_product_uses_hsn_rate_when_gst_is_blank(self):
        hsn = HsnCode.unscoped_objects.create(
            tenant=self.tenant, code="1234", description="Medicine", gst_rate="12"
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse("product_create"))
        self.assertFalse(response.context["form"].fields["gst_rate"].required)
        self.assertContains(response, "Leave blank to use the selected HSN rate.")
        data = {**self.product_data, "hsn": str(hsn.pk), "gst_rate": ""}
        self.assertRedirects(self.client.post(reverse("product_create"), data), reverse("inventory_list"))
        product = Product.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual(product.gst_rate, Decimal("12"))

        hsn.gst_rate = Decimal("5")
        hsn.save()
        product.refresh_from_db()
        self.assertEqual(product.gst_rate, Decimal("12"))
        self.assertRedirects(
            self.client.post(reverse("product_update", args=[product.pk]), data), reverse("inventory_list")
        )
        product.refresh_from_db()
        self.assertEqual(product.gst_rate, Decimal("5"))
        hsn.gst_rate = Decimal("0")
        hsn.save()
        self.assertRedirects(
            self.client.post(reverse("product_update", args=[product.pk]), data), reverse("inventory_list")
        )
        product.refresh_from_db()
        self.assertEqual(product.gst_rate, Decimal("0"))

    def test_product_gst_override_and_missing_rate_validation(self):
        hsn = HsnCode.unscoped_objects.create(
            tenant=self.tenant, code="1234", description="Medicine", gst_rate="12"
        )
        self.client.force_login(self.admin)
        data = {**self.product_data, "hsn": str(hsn.pk), "gst_rate": "0"}
        self.assertRedirects(self.client.post(reverse("product_create"), data), reverse("inventory_list"))
        product = Product.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual(product.gst_rate, Decimal("0"))
        self.assertRedirects(
            self.client.post(
                reverse("product_update", args=[product.pk]), {**data, "gst_rate": "18"}
            ),
            reverse("inventory_list"),
        )
        product.refresh_from_db()
        self.assertEqual(product.gst_rate, Decimal("18"))

        for data in [
            {**self.product_data, "gst_rate": ""},
            {**self.product_data, "hsn": str(self.other_hsn.pk), "gst_rate": ""},
            {**self.product_data, "hsn": str(hsn.pk), "gst_rate": "invalid"},
        ]:
            response = self.client.post(reverse("product_create"), data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
        self.assertEqual(Product.unscoped_objects.filter(tenant=self.tenant).count(), 1)

    def test_existing_batch_prevents_converting_to_composite(self):
        product = Product.unscoped_objects.create(
            tenant=self.tenant, manufacturer=self.manufacturer, name="Medicine", gst_rate="12"
        )
        Batch.unscoped_objects.create(
            tenant=self.tenant, product=product, batch_number="LOT", expiry_date="2030-08-31",
            mrp="100", purchase_rate="1", sale_rate="2",
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("product_update", args=[product.pk]),
            {
                **self.product_data,
                "is_composite": "on",
                "components-TOTAL_FORMS": "0",
                "components-INITIAL_FORMS": "0",
                "components-MIN_NUM_FORMS": "0",
                "components-MAX_NUM_FORMS": "1000",
            },
        )
        self.assertContains(response, "Cannot convert to a composite item because batches already exist")
        product.refresh_from_db()
        self.assertFalse(product.is_composite)

    def test_product_short_code_normalization_uniqueness_and_search(self):
        self.client.force_login(self.admin)
        # Other tenant can use the same short code
        Product.unscoped_objects.create(
            tenant=self.other_tenant, manufacturer=self.other_manufacturer,
            name="Other PCM", short_code="PCM650", gst_rate="12",
        )
        # Create with lowercase short code -> normalized to uppercase
        res1 = self.client.post(
            reverse("product_create"), {**self.product_data, "short_code": " pcm650 "}
        )
        self.assertRedirects(res1, reverse("inventory_list"))
        first = Product.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual(first.short_code, "PCM650")

        # Duplicate short code (case-insensitive) in same tenant is rejected
        dup = self.client.post(
            reverse("product_create"), {**self.product_data, "name": "Another", "short_code": "pcm650"}
        )
        self.assertEqual(dup.status_code, 200)
        self.assertIn("short_code", dup.context["form"].errors)

        # Multiple blank short codes are allowed
        res2 = self.client.post(
            reverse("product_create"), {**self.product_data, "name": "No Code One", "short_code": ""}
        )
        res3 = self.client.post(
            reverse("product_create"), {**self.product_data, "name": "No Code Two", "short_code": ""}
        )
        self.assertRedirects(res2, reverse("inventory_list"))
        self.assertRedirects(res3, reverse("inventory_list"))

        # Search finds product by short code and renders SKU
        listing = self.client.get(reverse("inventory_list"), {"q": "PCM650"})
        self.assertContains(listing, "SKU: PCM650")
        self.assertContains(listing, "Medicine")
        self.assertNotContains(listing, "No Code One")


@skipUnlessDBFeature("has_select_for_update")
class CompositeConversionConcurrencyTests(TransactionTestCase):
    def test_receipt_serializes_with_composite_toggle_edit(self):
        tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        manufacturer = Manufacturer.unscoped_objects.create(tenant=tenant, name="Brand", short_code="BR")
        product = Product.unscoped_objects.create(
            tenant=tenant, manufacturer=manufacturer, name="Medicine", gst_rate="12"
        )
        user = get_user_model().objects.create_user(username="admin", role="ADMIN", tenant=tenant)
        stock_ready, request_started, allow_commit = Event(), Event(), Event()
        data = {
            "name": "Medicine", "manufacturer": str(manufacturer.pk), "gst_rate": "12",
            "schedule_type": "GENERAL", "unit_label": "Strip",
            "min_stock_level": "0", "is_active": "on", "is_composite": "on",
            "components-TOTAL_FORMS": "0", "components-INITIAL_FORMS": "0",
            "components-MIN_NUM_FORMS": "0", "components-MAX_NUM_FORMS": "1000",
        }

        def receive():
            set_current_tenant(str(tenant.pk))
            try:
                with transaction.atomic():
                    receive_opening_stock(
                        submission_key=uuid4(),
                        product_id=product.pk, batch_number="LOT", expiry_date=date(2030, 8, 31),
                        mrp=Decimal("100"), purchase_rate=Decimal("1"),
                        sale_rate=Decimal("2"), quantity=10,
                    )
                    stock_ready.set()
                    if not allow_commit.wait(timeout=10):
                        raise TimeoutError("Timed out waiting to commit receipt.")
            finally:
                clear_tenant_context()
                connections.close_all()

        def edit():
            try:
                client = Client()
                client.force_login(user)
                if not stock_ready.wait(timeout=10):
                    raise TimeoutError("Timed out waiting for receipt.")
                return client.post(reverse("product_update", args=[product.pk]), data)
            finally:
                connections.close_all()

        original_queryset = ProductUpdateView.get_queryset

        def observed_queryset(view):
            queryset = original_queryset(view)
            request_started.set()
            return queryset

        with patch.object(ProductUpdateView, "get_queryset", observed_queryset):
            with ThreadPoolExecutor(max_workers=2) as executor:
                receipt = executor.submit(receive)
                update = executor.submit(edit)
                try:
                    self.assertTrue(request_started.wait(timeout=10))
                    with self.assertRaises(TimeoutError):
                        update.result(timeout=0.3)
                finally:
                    allow_commit.set()
                receipt.result(timeout=30)
                response = update.result(timeout=30)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cannot convert to a composite item because batches already exist")
        product.refresh_from_db()
        self.assertFalse(product.is_composite)


class CodeNormalizationTests(TestCase):
    def test_manufacturer_and_hsn_normalize_and_enforce_case_insensitive_uniqueness(self):
        from nmed.tenants.models import Tenant

        from .forms import HsnCodeForm, ManufacturerForm
        from .models import HsnCode, Manufacturer

        tenant = Tenant.objects.create(name="Agency", address="Addr", phone="1")
        set_current_tenant(str(tenant.pk))
        try:
            self.assertFalse(hasattr(HsnCodeForm, "clean_short_code"))
            Manufacturer.unscoped_objects.create(tenant=tenant, name="Cipla", short_code="CIP")
            mfr_form = ManufacturerForm(data={"name": "Dup", "short_code": " cip ", "is_active": True})
            self.assertFalse(mfr_form.is_valid())
            self.assertIn("short_code", mfr_form.errors)

            ok_mfr = ManufacturerForm(data={"name": "Lupin", "short_code": " lup ", "is_active": True})
            self.assertTrue(ok_mfr.is_valid())
            self.assertEqual(ok_mfr.cleaned_data["short_code"], "LUP")

            HsnCode.unscoped_objects.create(tenant=tenant, code="HSN3004", description="Existing", gst_rate="12")
            hsn_form = HsnCodeForm(data={"code": " hsn3004 ", "description": "Dup", "gst_rate": "12"})
            self.assertFalse(hsn_form.is_valid())
            self.assertIn("code", hsn_form.errors)

            ok_hsn = HsnCodeForm(data={"code": " hsn3005 ", "description": "Medicines", "gst_rate": "12"})
            self.assertTrue(ok_hsn.is_valid(), ok_hsn.errors)
            self.assertEqual(ok_hsn.cleaned_data["code"], "HSN3005")
        finally:
            clear_tenant_context()
