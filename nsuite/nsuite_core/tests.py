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


class UtilitiesAndSettingsTests(SimpleTestCase):
    def test_amount_in_words_carry_and_negative_amounts(self):
        from decimal import Decimal

        from nsuite_core.utils.text import amount_in_words

        self.assertEqual(amount_in_words(Decimal("10.999")), "Rupees Eleven Only")
        self.assertEqual(amount_in_words(Decimal("-10.50")), "Rupees Minus Ten And Fifty Paise Only")
        self.assertEqual(amount_in_words(Decimal("-0.00")), "Rupees Zero Only")

    def test_indian_number_format_negatives_and_decimals(self):
        from decimal import Decimal

        from nsuite_core.utils.text import indian_number_format

        self.assertEqual(indian_number_format(-123), "-123")
        self.assertEqual(indian_number_format(-12345), "-12,345")
        self.assertEqual(indian_number_format(Decimal("1234.99")), "1,234.99")
        self.assertEqual(indian_number_format(1234567), "12,34,567")
        with self.assertRaises(ValueError):
            indian_number_format(Decimal("NaN"))

    def test_parse_expiry_str_rejects_malformed_years(self):
        from datetime import date

        from nsuite_core.utils.dates import parse_expiry_str

        self.assertEqual(parse_expiry_str("08/27"), date(2027, 8, 31))
        self.assertEqual(parse_expiry_str("02/2028"), date(2028, 2, 29))
        for bad in ("08/202", "08/-5", "08/0025", "13/27", "00/27"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_expiry_str(bad)

    def test_django_52_storages_uses_whitenoise_manifest_in_production(self):
        from importlib import import_module

        from django.conf import settings

        prod = import_module("config.settings.production")
        self.assertEqual(
            prod.STORAGES["staticfiles"]["BACKEND"],
            "whitenoise.storage.CompressedManifestStaticFilesStorage",
        )
        self.assertEqual(
            settings.STORAGES["staticfiles"]["BACKEND"],
            "django.contrib.staticfiles.storage.StaticFilesStorage",
        )
        self.assertFalse(hasattr(settings, "STATICFILES_STORAGE"))

    def test_healthz_returns_ok_without_login_and_no_store(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_production_settings_trust_render_hostname_and_proxy(self):
        import os
        from importlib import import_module, reload
        from unittest.mock import patch

        prod = import_module("config.settings.production")
        try:
            with patch.dict(os.environ, {"RENDER_EXTERNAL_HOSTNAME": "nmed-demo.onrender.com"}):
                prod = reload(prod)
                self.assertEqual(prod.SECURE_PROXY_SSL_HEADER, ("HTTP_X_FORWARDED_PROTO", "https"))
                self.assertIn(r"^healthz/$", prod.SECURE_REDIRECT_EXEMPT)
                self.assertIn("nmed-demo.onrender.com", prod.ALLOWED_HOSTS)
                self.assertIn("https://nmed-demo.onrender.com", prod.CSRF_TRUSTED_ORIGINS)
        finally:
            reload(prod)

    def test_neon_pooled_database_url_disables_prepared_statements_and_persistent_conns(self):
        import os
        from importlib import import_module, reload
        from unittest.mock import patch

        base = import_module("config.settings.base")
        try:
            with (
                patch("pathlib.Path.exists", return_value=False),
                patch.dict(
                    os.environ,
                    {
                        "SECRET_KEY": "test-key",
                        "DATABASE_URL": "postgresql://u:p@ep-abc-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require",
                    },
                    clear=False,
                ),
            ):
                base = reload(base)
                db = base.DATABASES["default"]
                self.assertEqual(db["CONN_MAX_AGE"], 0)
                self.assertIsNone(db["OPTIONS"]["prepare_threshold"])
                self.assertTrue(db["DISABLE_SERVER_SIDE_CURSORS"])
            with (
                patch("pathlib.Path.exists", return_value=False),
                patch.dict(
                    os.environ,
                    {
                        "SECRET_KEY": "test-key",
                        "DATABASE_URL": "postgresql://u:p@ep-abc.ap-southeast-1.aws.neon.tech/neondb?sslmode=require",
                    },
                    clear=False,
                ),
            ):
                base = reload(base)
                db = base.DATABASES["default"]
                self.assertEqual(db["CONN_MAX_AGE"], 300)
                self.assertNotIn("prepare_threshold", db["OPTIONS"])
        finally:
            reload(base)
