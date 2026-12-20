from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Tenant


class TenantProfileTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="One", address="Address", phone="1")
        self.other = Tenant.objects.create(name="Two", address="Address", phone="2")
        self.admin = get_user_model().objects.create_user(username="admin", role="ADMIN", tenant=self.tenant)
        self.reader = get_user_model().objects.create_user(username="reader", role="READONLY", tenant=self.tenant)
        self.data = {
            "name": "Updated", "address": "Address", "phone": "1", "state_code": "37",
            "default_invoice_type": "TAX_INVOICE", "invoice_prefix": "INV", "purchase_prefix": "PUR",
            "credit_note_prefix": "CN", "debit_note_prefix": "DN", "short_expiry_days": "90",
            "critical_expiry_days": "30",
        }

    def test_admin_edits_only_assigned_agency(self):
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(reverse("tenant_profile"), self.data), reverse("dashboard"))
        self.tenant.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.tenant.name, "Updated")
        self.assertEqual(self.other.name, "Two")

    def test_invalid_threshold_and_unauthorized_edit(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("tenant_profile"), {**self.data, "critical_expiry_days": "91"})
        self.assertContains(response, "Critical threshold cannot exceed short expiry threshold.")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(reverse("tenant_profile"), self.data).status_code, 403)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.name, "One")

    def test_profile_validates_gstin_and_state_code(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("tenant_profile"), {
            **self.data, "gstin": "37abcde1234f1z5", "pan_no": "abcde1234f",
        })
        self.assertRedirects(response, reverse("dashboard"))
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.gstin, self.tenant.pan_no), ("37ABCDE1234F1Z5", "ABCDE1234F"))
        response = self.client.post(reverse("tenant_profile"), {
            **self.data, "gstin": "37ABCDE1234F1Z5", "state_code": "33",
        })
        self.assertContains(response, "State code must match the GSTIN.")
        response = self.client.post(reverse("tenant_profile"), {
            **self.data, "gstin": "37ABCDE1234F1Z5", "pan_no": "FGHIJ9876K",
        })
        self.assertContains(response, "PAN must match the GSTIN.")

    def test_only_superusers_can_manage_agencies_in_admin(self):
        self.reader.is_staff = True
        self.reader.save()
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("admin:tenants_tenant_changelist")).status_code, 403)
        superuser = get_user_model().objects.create_superuser(username="root", password="test-password")
        self.client.force_login(superuser)
        self.assertEqual(self.client.get(reverse("admin:tenants_tenant_add")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("admin:tenants_tenant_delete", args=[self.tenant.pk])).status_code,
            403,
        )

    def test_invoice_sequence_next_number_includes_financial_year(self):
        from .models import InvoiceSequence

        sequence = InvoiceSequence.objects.create(
            tenant=self.tenant, financial_year="2026-27",
            series_type=InvoiceSequence.SeriesType.SALE, prefix="INV",
        )
        self.assertEqual(sequence.next_number(), "INV-2026-27-0001")
        self.assertEqual(str(sequence), "INV-2026-27-0001")
        self.assertEqual(sequence.next_number(), "INV-2026-27-0002")

    def test_profile_exposes_logo_and_validates_prefixes(self):
        from .forms import TenantProfileForm

        self.assertIn("logo", TenantProfileForm.Meta.fields)
        self.client.force_login(self.admin)
        for bad in ("", "INV/1", "INV-1", "IN V"):
            with self.subTest(bad=bad):
                response = self.client.post(reverse("tenant_profile"), {**self.data, "invoice_prefix": bad})
                self.assertContains(response, "Prefix must be non-empty and contain only letters and digits.")
        self.assertContains(self.client.get(reverse("tenant_profile")), 'enctype="multipart/form-data"')
