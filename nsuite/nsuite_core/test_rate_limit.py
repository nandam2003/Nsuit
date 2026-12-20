from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from nmed.tenants.models import Tenant
from rest_framework.test import APIClient

from .throttles import ThrottledTokenObtainPairView, ThrottledTokenRefreshView


@override_settings(
    AUTH_RATE_LIMITS={
        "login": (2, 60),
        "signup": (2, 60),
        "password_reset": (2, 60),
        "password_reset_confirm": (2, 60),
    }
)
class AuthAndJwtRateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tenant = Tenant.objects.create(name="Agency", address="Addr", phone="1")
        self.user = get_user_model().objects.create_user(
            username="u1", email="u1@example.com", password="test-password", tenant=self.tenant
        )

    def tearDown(self):
        cache.clear()

    def test_login_post_is_rate_limited_but_get_is_not(self):
        url = reverse("login")
        for _ in range(2):
            resp = self.client.post(url, {"username": "u1", "password": "wrong"})
            self.assertEqual(resp.status_code, 200)
        blocked = self.client.post(url, {"username": "u1", "password": "wrong"})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertContains(blocked, "Too many attempts", status_code=429)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_signup_and_password_reset_are_rate_limited(self):
        for name, payload in (
            ("signup", {"email": "bad"}),
            ("password_reset", {"email": "nobody@example.com"}),
        ):
            with self.subTest(name=name):
                url = reverse(name)
                for _ in range(2):
                    resp = self.client.post(url, payload)
                    self.assertIn(resp.status_code, (200, 302))
                blocked = self.client.post(url, payload)
                self.assertEqual(blocked.status_code, 429)
                self.assertIn("Retry-After", blocked)

    def test_jwt_token_endpoints_have_scoped_throttles_and_block(self):
        self.assertEqual(ThrottledTokenObtainPairView.throttle_scope, "token")
        self.assertEqual(ThrottledTokenRefreshView.throttle_scope, "token_refresh")

        client = APIClient()
        url = reverse("token_obtain_pair")
        from rest_framework.throttling import ScopedRateThrottle

        with override_settings(
            REST_FRAMEWORK={
                "DEFAULT_AUTHENTICATION_CLASSES": [
                    "nsuite_core.api_auth.TenantJWTAuthentication",
                ],
                "DEFAULT_PERMISSION_CLASSES": [
                    "rest_framework.permissions.IsAuthenticated",
                ],
                "DEFAULT_THROTTLE_CLASSES": [
                    "rest_framework.throttling.ScopedRateThrottle",
                ],
                "DEFAULT_THROTTLE_RATES": {
                    "token": "2/min",
                    "token_refresh": "2/min",
                },
            }
        ):
            original_rates = dict(ScopedRateThrottle.THROTTLE_RATES)
            ScopedRateThrottle.THROTTLE_RATES = {"token": "2/min", "token_refresh": "2/min"}
            try:
                for _ in range(2):
                    r = client.post(url, {"username": "u1", "password": "wrong"}, format="json")
                    self.assertEqual(r.status_code, 401)
                blocked = client.post(url, {"username": "u1", "password": "wrong"}, format="json")
                self.assertEqual(blocked.status_code, 429)
            finally:
                ScopedRateThrottle.THROTTLE_RATES = original_rates
