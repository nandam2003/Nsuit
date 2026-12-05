from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.billing.services import post_sale
from nmed.billing.test_services import sale_fixtures
from nmed.ledger.models import PartyLedgerEntry
from nmed.tenants.models import Tenant

from .models import Party
from .views import PartyUpdateView


class PartyViewsTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        self.other = Tenant.objects.create(name="Two", address="Address", phone="2")
        self.admin = get_user_model().objects.create_user(username="admin", role="ADMIN", tenant=self.tenant)
        self.reader = get_user_model().objects.create_user(username="reader", role="READONLY", tenant=self.tenant)
        self.data = {
            "name": "Local shop", "party_type": "MEDICAL_SHOP", "credit_limit": "0",
            "credit_period_days": "30", "opening_balance": "0", "is_active": "on",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_create_search_and_isolate_parties(self):
        other = Party.unscoped_objects.create(tenant=self.other, name="Other shop", party_type="MEDICAL_SHOP")
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(reverse("party_create"), self.data), reverse("party_list"))
        self.assertContains(self.client.get(reverse("party_list"), {"q": "Local"}), "Local shop")
        self.assertNotContains(self.client.get(reverse("party_list")), "Other shop")
        self.assertEqual(self.client.get(reverse("party_update", args=[other.pk])).status_code, 404)
        party = Party.unscoped_objects.get(tenant=self.tenant)
        self.assertRedirects(
            self.client.post(reverse("party_update", args=[party.pk]), {**self.data, "name": "Updated"}),
            reverse("party_list"),
        )
        party.refresh_from_db()
        self.assertEqual(party.name, "Updated")

    def test_readonly_cannot_create_or_edit(self):
        party = Party.unscoped_objects.create(tenant=self.tenant, name="Original", party_type="DOCTOR")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("party_create"), self.data).status_code, 403)
        self.assertEqual(self.client.post(reverse("party_update", args=[party.pk]), self.data).status_code, 403)
        party.refresh_from_db()
        self.assertEqual(party.name, "Original")

    def test_opening_balance_is_locked_after_posting(self):
        party = Party.unscoped_objects.create(tenant=self.tenant, name="Original", party_type="DOCTOR")
        PartyLedgerEntry.unscoped_objects.create(
            tenant=self.tenant, party=party, entry_date="2026-11-28", entry_type="SALE", debit="10"
        )
        self.client.force_login(self.admin)
        response = self.client.post(reverse("party_update", args=[party.pk]), {
            **self.data, "name": "Original", "party_type": "DOCTOR", "opening_balance": "50",
        })
        self.assertContains(response, "Opening balance and date cannot be changed after ledger entries exist.")
        party.refresh_from_db()
        self.assertEqual(party.opening_balance, 0)

    def test_regulatory_identifiers_are_validated(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("party_create"), {
            **self.data, "gstin": "37abcde1234f1z5", "state_code": "37",
            "pan_no": "abcde1234f", "aadhaar_no": "123456789012",
        })
        self.assertRedirects(response, reverse("party_list"))
        party = Party.unscoped_objects.get(tenant=self.tenant)
        self.assertEqual((party.gstin, party.pan_no), ("37ABCDE1234F1Z5", "ABCDE1234F"))
        response = self.client.post(reverse("party_create"), {
            **self.data, "gstin": "bad", "state_code": "X", "pan_no": "bad", "aadhaar_no": "123",
        })
        for error in (
            "State code must contain two digits.", "Enter a valid 15-character GSTIN format.",
            "Enter a valid 10-character PAN format.", "Aadhaar must contain 12 digits.",
        ):
            self.assertContains(response, error)


@skipUnlessDBFeature("has_select_for_update")
class OpeningBalanceConcurrencyTests(TransactionTestCase):
    def test_posting_serializes_with_opening_balance_edit(self):
        tenant, customer, _, _, line = sale_fixtures()
        admin = get_user_model().objects.create_user(username="admin", role="ADMIN", tenant=tenant)
        posted, request_started, allow_commit = Event(), Event(), Event()
        data = {
            "name": "Customer", "party_type": "MEDICAL_SHOP", "credit_limit": "0",
            "credit_period_days": "30", "opening_balance": "50", "is_active": "on",
        }

        def post_invoice():
            set_current_tenant(str(tenant.pk))
            try:
                with transaction.atomic():
                    post_sale(
                        submission_key=uuid4(), customer_id=customer.pk, bill_date=date(2026, 11, 28),
                        invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
                    )
                    posted.set()
                    if not allow_commit.wait(timeout=10):
                        raise TimeoutError("Timed out waiting to commit invoice.")
            finally:
                clear_tenant_context()
                connections.close_all()

        def edit():
            try:
                client = Client()
                client.force_login(admin)
                if not posted.wait(timeout=10):
                    raise TimeoutError("Timed out waiting for invoice.")
                return client.post(reverse("party_update", args=[customer.pk]), data)
            finally:
                connections.close_all()

        original_queryset = PartyUpdateView.get_queryset

        def observed_queryset(view):
            queryset = original_queryset(view)
            request_started.set()
            return queryset

        with patch.object(PartyUpdateView, "get_queryset", observed_queryset):
            with ThreadPoolExecutor(max_workers=2) as executor:
                invoice = executor.submit(post_invoice)
                update = executor.submit(edit)
                try:
                    self.assertTrue(request_started.wait(timeout=10))
                    with self.assertRaises(TimeoutError):
                        update.result(timeout=0.3)
                finally:
                    allow_commit.set()
                invoice.result(timeout=30)
                response = update.result(timeout=30)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Opening balance and date cannot be changed after ledger entries exist.")
        customer.refresh_from_db()
        self.assertEqual(customer.opening_balance, 0)
