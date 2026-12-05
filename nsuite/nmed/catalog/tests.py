from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from nsuite_core.context import clear_tenant_context

from nmed.tenants.models import Tenant

from .models import Manufacturer


class ManufacturerViewsTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="First", address="Address", phone="1")
        self.other_tenant = Tenant.objects.create(name="Second", address="Address", phone="2")
        self.admin = get_user_model().objects.create_user(
            username="admin", password="test-password", tenant=self.tenant, role="ADMIN"
        )
        self.billing = get_user_model().objects.create_user(
            username="billing", password="test-password", tenant=self.tenant, role="BILLING"
        )
        self.other = Manufacturer.unscoped_objects.create(
            tenant=self.other_tenant, name="Other manufacturer", short_code="OTHER"
        )
        self.data = {"name": "Example manufacturer", "short_code": "EX", "is_active": "on"}

    def tearDown(self):
        clear_tenant_context()

    def test_admin_can_create_and_edit_manufacturer(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("manufacturer_create"), self.data)
        self.assertRedirects(response, reverse("manufacturer_list"))
        manufacturer = Manufacturer.unscoped_objects.get(tenant=self.tenant, short_code="EX")
        self.assertEqual(manufacturer.name, "Example manufacturer")
        response = self.client.post(
            reverse("manufacturer_update", args=[manufacturer.pk]),
            {**self.data, "name": "Updated"},
        )
        self.assertRedirects(response, reverse("manufacturer_list"))
        manufacturer.refresh_from_db()
        self.assertEqual(manufacturer.name, "Updated")

    def test_tenant_isolation_and_duplicate_codes(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("manufacturer_list"))
        self.assertNotContains(response, self.other.name)
        self.assertEqual(self.client.get(reverse("manufacturer_update", args=[self.other.pk])).status_code, 404)
        self.assertRedirects(self.client.post(reverse("manufacturer_create"), self.data), reverse("manufacturer_list"))
        response = self.client.post(reverse("manufacturer_create"), self.data)
        self.assertContains(response, "This manufacturer code is already in use.")
        self.assertEqual(Manufacturer.unscoped_objects.filter(tenant=self.tenant).count(), 1)

    def test_billing_role_cannot_modify_manufacturers(self):
        manufacturer = Manufacturer.unscoped_objects.create(
            tenant=self.tenant, name="Existing", short_code="EX"
        )
        self.client.force_login(self.billing)
        self.assertEqual(self.client.get(reverse("manufacturer_list")).status_code, 200)
        self.assertEqual(self.client.post(reverse("manufacturer_create"), self.data).status_code, 403)
        self.assertEqual(
            self.client.post(reverse("manufacturer_update", args=[manufacturer.pk]), self.data).status_code,
            403,
        )
        manufacturer.refresh_from_db()
        self.assertEqual(manufacturer.name, "Existing")
        self.assertEqual(Manufacturer.unscoped_objects.filter(tenant=self.tenant).count(), 1)

    def test_code_can_be_used_by_different_tenants(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("manufacturer_create"), {**self.data, "short_code": self.other.short_code}
        )
        self.assertRedirects(response, reverse("manufacturer_list"))
        self.assertTrue(
            Manufacturer.unscoped_objects.filter(
                tenant=self.tenant, short_code=self.other.short_code
            ).exists()
        )

    def test_manufacturer_search(self):
        Manufacturer.unscoped_objects.create(tenant=self.tenant, name="Example", short_code="EX")
        self.client.force_login(self.billing)
        self.assertContains(self.client.get(reverse("manufacturer_list"), {"q": "EX"}), "Example")
        self.assertNotContains(self.client.get(reverse("manufacturer_list"), {"q": "absent"}), "Example")

    def test_user_without_tenant_cannot_access_manufacturers(self):
        user = get_user_model().objects.create_user(username="unassigned", role="ADMIN")
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("manufacturer_list")).status_code, 403)
        self.assertEqual(self.client.post(reverse("manufacturer_create"), self.data).status_code, 403)
