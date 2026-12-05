from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse
from nmed.parties.models import Party
from nmed.tenants.models import Tenant

from nsuite_core.context import clear_tenant_context, get_current_tenant_id, set_current_tenant
from nsuite_core.middleware import TenantContextMiddleware


class TenantMiddlewareTests(SimpleTestCase):
    def tearDown(self):
        clear_tenant_context()

    def test_context_is_cleared_when_view_raises(self):
        request = RequestFactory().get("/")
        request.user = SimpleNamespace(is_authenticated=True, tenant_id="tenant-one")

        def failing_view(request):
            self.assertEqual(get_current_tenant_id(), "tenant-one")
            raise ValueError("view failed")

        with self.assertRaisesMessage(ValueError, "view failed"):
            TenantContextMiddleware(failing_view)(request)
        self.assertIsNone(get_current_tenant_id())


class FoundationTests(TestCase):
    def setUp(self):
        self.first = Tenant.objects.create(name="First agency", address="Address", phone="1")
        self.second = Tenant.objects.create(name="Second agency", address="Address", phone="2")
        self.user = get_user_model().objects.create_user(
            username="operator", password="test-password", tenant=self.first
        )

    def tearDown(self):
        clear_tenant_context()

    def test_tenant_manager_scopes_queries_and_requires_context(self):
        Party.unscoped_objects.create(
            tenant=self.first, name="First party", party_type=Party.PartyType.DOCTOR
        )
        Party.unscoped_objects.create(
            tenant=self.second, name="Second party", party_type=Party.PartyType.DOCTOR
        )
        with self.assertRaisesMessage(RuntimeError, "Tenant context is not set"):
            Party.objects.count()
        set_current_tenant(str(self.first.pk))
        self.assertEqual(list(Party.objects.values_list("name", flat=True)), ["First party"])

    def test_login_redirects_to_existing_dashboard(self):
        response = self.client.post(
            reverse("login"), {"username": "operator", "password": "test-password"}, follow=True
        )
        self.assertRedirects(response, reverse("dashboard"))
        self.assertContains(response, "First agency")

    def test_dashboard_requires_login_and_logout_is_post(self):
        self.assertRedirects(
            self.client.get(reverse("dashboard")), f"{reverse('login')}?next=/"
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"))

    def test_staff_cannot_access_cross_tenant_user_admin(self):
        self.user.is_staff = True
        self.user.save()
        permission = Permission.objects.get(content_type__app_label="nsuite_core", codename="view_user")
        self.user.user_permissions.add(permission)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("admin:nsuite_core_user_changelist")).status_code, 403)
