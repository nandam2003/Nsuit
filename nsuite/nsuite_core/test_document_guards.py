from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import TestCase
from nmed.billing.models import SalesInvoice, SalesItem
from nmed.billing.return_service import ReturnLine, post_sales_return
from nmed.billing.services import post_sale
from nmed.billing.test_services import sale_fixtures
from nmed.inventory.models import StockMovement
from nmed.ledger.models import PartyLedgerEntry, PaymentAllocation, PaymentVoucher
from nmed.ledger.services import InvoiceAllocation, post_voucher
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseItem, PurchaseReturn, PurchaseReturnItem
from nmed.purchasing.return_service import PurchaseReturnLine, post_purchase_return
from nmed.purchasing.services import PurchaseLine, receive_purchase

from nsuite_core.context import clear_tenant_context, set_current_tenant


class FinalizedDocumentGuardTests(TestCase):
    def setUp(self):
        self.tenant, self.customer, _, self.batch, line = sale_fixtures()
        set_current_tenant(str(self.tenant.pk))
        self.invoice = post_sale(
            submission_key=uuid4(), customer_id=self.customer.pk, bill_date=date(2026, 11, 28),
            invoice_type="TAX_INVOICE", payment_mode="CREDIT", lines=[line],
        )
        self.item = SalesItem.objects.get()
        self.voucher = post_voucher(
            submission_key=uuid4(), party_id=self.customer.pk, voucher_type="RECEIPT",
            voucher_date=date(2026, 11, 29), amount=Decimal("200"), payment_mode="CASH",
            allocations=(InvoiceAllocation(self.invoice.pk, Decimal("200")),),
        )

    def tearDown(self):
        clear_tenant_context()

    def assert_blocked(self, operation):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                operation()

    def test_final_invoice_and_items_reject_update_delete_and_insert(self):
        self.assert_blocked(lambda: SalesInvoice.objects.filter(pk=self.invoice.pk).update(net_amount=0))
        self.assert_blocked(lambda: SalesItem.objects.filter(pk=self.item.pk).update(qty=1))
        self.assert_blocked(lambda: SalesItem.objects.filter(pk=self.item.pk).delete())
        self.assert_blocked(lambda: SalesItem.objects.create(
            tenant=self.tenant, invoice=self.invoice, batch=self.batch, product_name="Extra",
            mfr_code="BR", batch_number="ABC", expiry_date=self.batch.expiry_date,
            mrp=Decimal("100"), qty=1, rate=Decimal("1"),
        ))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.net_amount, Decimal("504"))

    def test_posted_stock_vouchers_and_allocations_are_immutable(self):
        movement = StockMovement.objects.get()
        allocation = PaymentAllocation.objects.get()
        self.assert_blocked(lambda: StockMovement.objects.filter(pk=movement.pk).update(qty_change=0))
        self.assert_blocked(lambda: StockMovement.objects.filter(pk=movement.pk).delete())
        self.assert_blocked(lambda: PaymentVoucher.objects.filter(pk=self.voucher.pk).update(amount=1))
        self.assert_blocked(lambda: PaymentAllocation.objects.filter(pk=allocation.pk).delete())

    def test_ledger_allows_recalculated_balance_but_not_amounts_or_deletion(self):
        entry = PartyLedgerEntry.objects.filter(entry_type=PartyLedgerEntry.EntryType.SALE).get()
        PartyLedgerEntry.objects.filter(pk=entry.pk).update(running_balance=Decimal("600"))
        self.assert_blocked(lambda: PartyLedgerEntry.objects.filter(pk=entry.pk).update(debit=1))
        self.assert_blocked(lambda: PartyLedgerEntry.objects.filter(pk=entry.pk).delete())

    def test_return_and_purchase_documents_are_guarded(self):
        note = post_sales_return(
            submission_key=uuid4(), invoice_id=self.invoice.pk, return_date=date(2026, 11, 29),
            reason="", lines=[ReturnLine(self.item.pk, 1, 0, False)],
        )
        self.assert_blocked(lambda: note.items.update(qty_returned=2))
        supplier = Party.objects.create(tenant=self.tenant, name="Supplier", party_type="SUPPLIER", state_code="37")
        purchase = receive_purchase(
            supplier_id=supplier.pk, bill_date=date(2026, 11, 28), supplier_invoice_no="SUP",
            supplier_invoice_date=date(2026, 11, 28), invoice_type="TAX_INVOICE", payment_mode="CREDIT",
            lines=[PurchaseLine(
                product_id=self.batch.product_id, batch_number="PUR", expiry_date=date(2030, 8, 31),
                mrp=Decimal("100"), quantity=1, free_quantity=0, unit="UNIT", rate=Decimal("100"),
                sale_rate=Decimal("120"), discount_pct=Decimal("0"), gst_rate=Decimal("12"),
            )],
        )
        item = PurchaseItem.objects.get(invoice=purchase)
        debit = post_purchase_return(
            submission_key=uuid4(), invoice_id=purchase.pk, return_date=date(2026, 11, 29),
            reason="EXCESS", notes="", lines=[PurchaseReturnLine(item.pk, 1, 0)],
        )
        self.assert_blocked(lambda: PurchaseItem.objects.filter(pk=item.pk).update(qty=2))
        self.assert_blocked(lambda: PurchaseReturn.objects.filter(pk=debit.pk).update(net_amount=0))
        self.assert_blocked(lambda: PurchaseReturnItem.objects.filter(return_invoice=debit).update(qty=0))

    def test_draft_documents_can_still_be_modified(self):
        draft = SalesInvoice.objects.create(
            tenant=self.tenant, customer=self.customer, bill_date=date(2026, 11, 28),
            status=SalesInvoice.Status.DRAFT,
        )
        SalesInvoice.objects.filter(pk=draft.pk).update(message="Draft changed")
        draft.refresh_from_db()
        self.assertEqual(draft.message, "Draft changed")
