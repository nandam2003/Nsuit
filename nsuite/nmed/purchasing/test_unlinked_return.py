from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from nsuite_core.context import clear_tenant_context, set_current_tenant

from nmed.inventory.models import StockMovement
from nmed.inventory.services import receive_opening_stock
from nmed.ledger.models import PartyLedgerEntry

from .models import PurchaseReturn
from .return_service import post_unlinked_expiry_return
from .tests import purchase_fixtures


class UnlinkedExpiryReturnTests(TestCase):
    def setUp(self):
        self.tenant, self.supplier, self.product, _ = purchase_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.batch = receive_opening_stock(
            submission_key=uuid4(), product_id=self.product.pk, batch_number="OPEN",
            expiry_date=date(2020, 12, 31), mrp=Decimal("100"),
            purchase_rate=Decimal("4"), sale_rate=Decimal("6"), quantity=100,
        )
        self.data = {
            "submission_key": uuid4(), "batch_id": self.batch.pk, "supplier_id": self.supplier.pk,
            "return_date": timezone.localdate(), "quantity": 3, "unit": "STRIP", "rate": Decimal("50"),
            "discount_pct": Decimal("10"), "gst_rate": Decimal("12"), "invoice_type": "TAX_INVOICE",
            "notes": "Supplier agreed",
        }

    def tearDown(self):
        clear_tenant_context()

    def test_expired_opening_stock_posts_debit_and_prevents_replay(self):
        note = post_unlinked_expiry_return(**self.data)
        self.assertIsNone(note.original_invoice_id)
        self.assertEqual(note.net_amount, Decimal("151.20"))
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 70)
        self.assertEqual(StockMovement.objects.filter(reference_id=note.pk).get().qty_change, -30)
        self.assertEqual(PartyLedgerEntry.objects.get().debit, Decimal("151.20"))
        with self.assertRaisesMessage(ValidationError, "already submitted"):
            post_unlinked_expiry_return(**self.data)
        self.assertEqual(PurchaseReturn.objects.count(), 1)

    def test_rejects_bad_date_and_insufficient_stock(self):
        for changes in ({"return_date": date(2020, 12, 31)}, {"quantity": 11}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                post_unlinked_expiry_return(**{**self.data, **changes})
        self.batch.refresh_from_db()
        self.assertEqual(self.batch.current_qty, 100)
        self.assertFalse(PurchaseReturn.objects.exists())

    def test_ui_can_post_without_original_purchase(self):
        clear_tenant_context()
        user = get_user_model().objects.create_user(username="billing", tenant=self.tenant, role="BILLING")
        self.client.force_login(user)
        url = reverse("unlinked_expiry_return", args=[self.batch.pk])
        rendered = self.client.get(url)
        discount = rendered.context["form"]["discount_pct"]
        self.assertFalse(discount.field.required)
        self.assertNotIn("required", str(discount))
        unit_values = [value for value, _label in rendered.context["form"].fields["unit"].choices]
        self.assertIn("UNIT", unit_values)
        self.assertContains(rendered, self.batch.product.base_unit_label)
        response = self.client.post(url, {
            "submission_key": str(uuid4()), "supplier": str(self.supplier.pk),
            "return_date": timezone.localdate().isoformat(), "quantity": "3", "unit": "STRIP",
            "rate": "50", "discount_pct": "", "gst_rate": "12", "invoice_type": "TAX_INVOICE",
            "notes": "Supplier agreed",
        })
        note = PurchaseReturn.unscoped_objects.get()
        self.assertRedirects(response, reverse("purchase_return_detail", args=[note.pk]))
        self.assertContains(self.client.get(reverse("purchase_return_print", args=[note.pk])), "DEBIT NOTE")
