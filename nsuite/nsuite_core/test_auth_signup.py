import re

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from nmed.tenants.models import Tenant

User = get_user_model()


class Phase1AuthTests(TestCase):
    def setUp(self):
        cache.clear()

    def _signup_payload(self, **overrides):
        data = {
            "full_name": "Arjun Rao",
            "organization_name": "Sri Sai Pharma",
            "email": "Arjun@SriSai.com",
            "password1": "Str0ng!Pass#2026",
            "password2": "Str0ng!Pass#2026",
        }
        data.update(overrides)
        return data

    def test_signup_creates_admin_and_minimal_tenant_and_logs_in(self):
        response = self.client.post(reverse("signup"), self._signup_payload(), follow=True)
        self.assertRedirects(response, reverse("dashboard"))
        self.assertContains(response, "Sri Sai Pharma")

        user = User.objects.get(email="arjun@srisai.com")
        self.assertEqual(user.first_name, "Arjun")
        self.assertEqual(user.last_name, "Rao")
        self.assertEqual(user.role, User.Role.ADMIN)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertIsNotNone(user.tenant)
        self.assertEqual(user.tenant.name, "Sri Sai Pharma")
        self.assertEqual(user.tenant.address, "")
        self.assertEqual(user.tenant.phone, "")

    def test_signup_rejects_duplicate_email_case_insensitively(self):
        self.client.post(reverse("signup"), self._signup_payload(email="owner@agency.com"))
        self.client.logout()

        response = self.client.post(
            reverse("signup"),
            self._signup_payload(email="OWNER@Agency.com", organization_name="Other Agency"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")
        self.assertEqual(Tenant.objects.filter(name="Other Agency").count(), 0)

    def test_db_constraint_allows_multiple_blank_emails_but_blocks_ci_duplicates(self):
        User.objects.create_user(username="legacy1", email="", password="test-password")
        User.objects.create_user(username="legacy2", email="", password="test-password")
        User.objects.create_user(username="u1", email="dup@example.com", password="test-password")
        with self.assertRaises(IntegrityError):
            User.objects.create_user(username="u2", email="DUP@example.com", password="test-password")

    def test_signup_handles_same_email_local_part_across_domains(self):
        self.client.post(reverse("signup"), self._signup_payload(email="owner@alpha.com"))
        self.client.logout()
        response = self.client.post(
            reverse("signup"),
            self._signup_payload(email="owner@beta.com", organization_name="Beta Pharma"),
            follow=True,
        )
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(User.objects.filter(email__in=["owner@alpha.com", "owner@beta.com"]).count(), 2)

    def test_signup_rejects_mismatched_and_weak_passwords(self):
        response = self.client.post(
            reverse("signup"), self._signup_payload(password2="Different!Pass#2026")
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "match")

        response = self.client.post(
            reverse("signup"), self._signup_payload(password1="12345678", password2="12345678")
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.count(), 0)

    def test_login_supports_email_and_legacy_username(self):
        tenant = Tenant.objects.create(name="Med Agency")
        User.objects.create_user(
            username="arjun_internal",
            email="arjun@medagency.com",
            password="Str0ng!Pass#2026",
            tenant=tenant,
        )

        # Case-insensitive email with whitespace
        response = self.client.post(
            reverse("login"),
            {"username": "  ARJUN@MedAgency.com  ", "password": "Str0ng!Pass#2026"},
            follow=True,
        )
        self.assertRedirects(response, reverse("dashboard"))
        self.client.logout()

        # Legacy username still works
        response = self.client.post(
            reverse("login"),
            {"username": "arjun_internal", "password": "Str0ng!Pass#2026"},
            follow=True,
        )
        self.assertRedirects(response, reverse("dashboard"))

    def test_authenticated_user_redirected_from_signup_and_login(self):
        self.client.post(reverse("signup"), self._signup_payload())
        self.assertRedirects(self.client.get(reverse("signup")), reverse("dashboard"))
        self.assertRedirects(self.client.get(reverse("login")), reverse("dashboard"))

    def test_auth_pages_set_private_no_store_headers(self):
        for name in ("login", "signup", "password_reset", "password_reset_done"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200)
            self.assertIn("private", response["Cache-Control"])
            self.assertIn("no-store", response["Cache-Control"])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_password_reset_flow_and_non_enumeration(self):
        tenant = Tenant.objects.create(name="Reset Agency")
        user = User.objects.create_user(
            username="reset_user",
            email="reset@agency.com",
            password="Old!Password#2026",
            first_name="Meera",
            tenant=tenant,
        )

        # Non-existing email redirects to the exact same done page without sending mail.
        resp_missing = self.client.post(
            reverse("password_reset"), {"email": "nobody@agency.com"}, follow=True
        )
        self.assertRedirects(resp_missing, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

        # Existing email (mixed case) sends a single reset email.
        resp_ok = self.client.post(
            reverse("password_reset"), {"email": "RESET@Agency.com"}, follow=True
        )
        self.assertRedirects(resp_ok, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        match = re.search(r"/password-reset/confirm/[^/\s]+/[^/\s]+/", body)
        self.assertIsNotNone(match)

        confirm_url = match.group(0)
        # Follow Django's redirect to the set-password session token URL.
        confirm_page = self.client.get(confirm_url, follow=True)
        self.assertEqual(confirm_page.status_code, 200)
        post_url = confirm_page.redirect_chain[-1][0]

        complete = self.client.post(
            post_url,
            {"new_password1": "New!Password#2026", "new_password2": "New!Password#2026"},
            follow=True,
        )
        self.assertRedirects(complete, reverse("password_reset_complete"))

        user.refresh_from_db()
        self.assertFalse(user.check_password("Old!Password#2026"))
        self.assertTrue(user.check_password("New!Password#2026"))

        # Token cannot be reused.
        reused = self.client.get(confirm_url, follow=True)
        self.assertContains(reused, "invalid or has already been used")
