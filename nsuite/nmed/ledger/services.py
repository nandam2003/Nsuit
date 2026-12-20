from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F, Sum
from nsuite_core.context import get_current_tenant_id
from nsuite_core.utils.dates import financial_year_for
from nsuite_core.utils.money import round2

from nmed.billing.models import SalesInvoice, SalesReturn
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseInvoice, PurchaseReturn
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import PartyLedgerEntry, PaymentAllocation, PaymentVoucher, PurchasePaymentAllocation


@dataclass(frozen=True)
class InvoiceAllocation:
    invoice_id: UUID
    amount: Decimal


def party_current_balance(party: Party, *, as_of: date) -> Decimal:
    """Return a party's ledger balance as of `as_of` (positive = party owes us)."""
    totals = PartyLedgerEntry.objects.filter(
        party_id=party.pk, entry_date__lte=as_of
    ).aggregate(debits=Sum("debit"), credits=Sum("credit"))
    opening = (
        party.opening_balance
        if not party.opening_balance_date or party.opening_balance_date <= as_of
        else Decimal("0")
    )
    return opening + (totals["debits"] or Decimal("0")) - (totals["credits"] or Decimal("0"))


def post_party_entry(*, tenant, party, entry_date, entry_type, reference_no, reference_id, debit, credit):
    """Post while the caller holds the party row lock within an atomic transaction."""
    if not connection.in_atomic_block:
        raise RuntimeError("Ledger posting requires an atomic transaction and a locked party.")
    if party.tenant_id != tenant.pk:
        raise ValueError("Party belongs to a different tenant.")
    if not all(isinstance(value, Decimal) and value.is_finite() and value >= 0 for value in (debit, credit)):
        raise ValueError("Debit and credit must be non-negative finite Decimals.")
    entries = PartyLedgerEntry.objects.filter(party=party)
    prior = entries.filter(entry_date__lte=entry_date).aggregate(
        debits=Sum("debit"), credits=Sum("credit")
    )
    opening = (
        party.opening_balance
        if not party.opening_balance_date or party.opening_balance_date <= entry_date
        else Decimal("0")
    )
    balance = (
        opening
        + (prior["debits"] or Decimal("0"))
        - (prior["credits"] or Decimal("0"))
        + debit
        - credit
    )
    entries.filter(entry_date__gt=entry_date).update(
        running_balance=F("running_balance") + debit - credit
    )
    return PartyLedgerEntry.objects.create(
        tenant=tenant, party=party, entry_date=entry_date, entry_type=entry_type,
        reference_no=reference_no, reference_id=reference_id, debit=debit, credit=credit,
        running_balance=balance,
    )


@transaction.atomic
def post_voucher(
    *, submission_key: UUID, party_id: UUID, voucher_type: str, voucher_date: date, amount: Decimal,
    payment_mode: str, reference_no: str = "", bank_name: str = "", narration: str = "",
    allocations: tuple[InvoiceAllocation, ...] = (),
    purchase_allocations: tuple[InvoiceAllocation, ...] = (),
) -> PaymentVoucher:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID):
        raise ValidationError("A valid voucher submission key is required.")
    if voucher_type not in PaymentVoucher.VoucherType.values or payment_mode not in PaymentVoucher.PaymentMode.values:
        raise ValidationError("Invalid voucher type or payment mode.")
    if not isinstance(voucher_date, date):
        raise ValidationError("Voucher date is required.")
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0 or amount != round2(amount):
        raise ValidationError("Amount must be positive with at most two decimal places.")
    if voucher_type != PaymentVoucher.VoucherType.RECEIPT and allocations:
        raise ValidationError("Only customer receipts can be allocated to sales invoices.")
    if voucher_type != PaymentVoucher.VoucherType.PAYMENT and purchase_allocations:
        raise ValidationError("Only supplier payments can be allocated to purchases.")
    if (
        len({allocation.invoice_id for allocation in allocations}) != len(allocations)
        or len({allocation.invoice_id for allocation in purchase_allocations}) != len(purchase_allocations)
    ):
        raise ValidationError("An invoice can only be allocated once per voucher.")
    if any(
        not isinstance(allocation.amount, Decimal) or not allocation.amount.is_finite()
        or allocation.amount <= 0 or allocation.amount != round2(allocation.amount)
        for allocation in (*allocations, *purchase_allocations)
    ):
        raise ValidationError("Allocation amounts must be positive with at most two decimal places.")
    if sum((allocation.amount for allocation in (*allocations, *purchase_allocations)), Decimal("0")) > amount:
        raise ValidationError("Allocations cannot exceed the voucher amount.")

    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    if PaymentVoucher.objects.filter(submission_key=submission_key).exists():
        raise ValidationError("This voucher was already submitted. Check the voucher list.")
    try:
        party = Party.objects.select_for_update().get(pk=party_id, is_active=True)
    except Party.DoesNotExist as exc:
        raise ValidationError("The selected party is unavailable.") from exc
    if voucher_type in (PaymentVoucher.VoucherType.RECEIPT, PaymentVoucher.VoucherType.REFUND) and not party.is_customer:
        raise ValidationError("A receipt or refund must be for a customer.")
    if voucher_type == PaymentVoucher.VoucherType.PAYMENT and not party.is_supplier:
        raise ValidationError("A payment must be for a supplier.")

    ids = {allocation.invoice_id for allocation in allocations}
    invoices = {
        invoice.pk: invoice
        for invoice in SalesInvoice.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    }
    if len(invoices) != len(ids):
        raise ValidationError("One or more invoices are unavailable.")
    for allocation in allocations:
        invoice = invoices[allocation.invoice_id]
        if (
            invoice.customer_id != party.pk or invoice.status != SalesInvoice.Status.FINAL
            or invoice.payment_mode != SalesInvoice.PaymentMode.CREDIT
        ):
            raise ValidationError("Each allocation must reference a finalized credit invoice for this customer.")
        if voucher_date < invoice.bill_date:
            raise ValidationError("A receipt cannot be allocated before its invoice date.")
        allocated = PaymentAllocation.objects.filter(invoice=invoice).aggregate(total=Sum("amount"))["total"]
        returned = SalesReturn.objects.filter(
            original_invoice=invoice, status=SalesReturn.Status.FINAL
        ).aggregate(total=Sum("net_amount"))["total"]
        if allocation.amount > invoice.net_amount - (allocated or Decimal("0")) - (returned or Decimal("0")):
            raise ValidationError(f"Allocation exceeds outstanding amount for invoice {invoice.bill_number}.")

    purchase_ids = {allocation.invoice_id for allocation in purchase_allocations}
    purchases = {
        purchase.pk: purchase
        for purchase in PurchaseInvoice.objects.select_for_update().filter(pk__in=purchase_ids).order_by("pk")
    }
    if len(purchases) != len(purchase_ids):
        raise ValidationError("One or more purchases are unavailable.")
    for allocation in purchase_allocations:
        purchase = purchases[allocation.invoice_id]
        if (
            purchase.supplier_id != party.pk or purchase.status != PurchaseInvoice.Status.FINAL
            or purchase.payment_mode != PurchaseInvoice.PaymentMode.CREDIT
        ):
            raise ValidationError("Each allocation must reference a finalized credit purchase for this supplier.")
        if voucher_date < purchase.bill_date:
            raise ValidationError("A payment cannot be allocated before its purchase date.")
        allocated = PurchasePaymentAllocation.objects.filter(invoice=purchase).aggregate(total=Sum("amount"))["total"]
        returned = PurchaseReturn.objects.filter(
            original_invoice=purchase, status=PurchaseReturn.Status.FINAL
        ).aggregate(total=Sum("net_amount"))["total"]
        if allocation.amount > purchase.net_amount - (allocated or Decimal("0")) - (returned or Decimal("0")):
            raise ValidationError(f"Allocation exceeds outstanding amount for purchase {purchase.bill_number}.")

    year = financial_year_for(voucher_date)
    is_receipt = voucher_type == PaymentVoucher.VoucherType.RECEIPT
    is_refund = voucher_type == PaymentVoucher.VoucherType.REFUND
    series = (
        InvoiceSequence.SeriesType.RECEIPT if is_receipt else
        InvoiceSequence.SeriesType.REFUND if is_refund else InvoiceSequence.SeriesType.PAYMENT
    )
    prefix = "RCPT" if is_receipt else "RFND" if is_refund else "PAY"
    sequence, _ = InvoiceSequence.objects.get_or_create(
        tenant=tenant, financial_year=year, series_type=series,
        defaults={"prefix": prefix},
    )
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    if sequence.last_number >= 999999999:
        raise ValidationError("The voucher sequence is exhausted.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    voucher = PaymentVoucher(
        tenant=tenant, party=party, voucher_type=voucher_type, voucher_date=voucher_date,
        submission_key=submission_key,
        voucher_number=f"{sequence.prefix}-{year}-{sequence.last_number:04d}", amount=amount,
        payment_mode=payment_mode, reference_no=reference_no, bank_name=bank_name, narration=narration,
    )
    voucher.full_clean()
    voucher.save()
    for allocation in allocations:
        invoice = invoices[allocation.invoice_id]
        payment_allocation = PaymentAllocation(
            tenant=tenant, voucher=voucher, invoice=invoice, amount=allocation.amount
        )
        payment_allocation.full_clean()
        payment_allocation.save()
        voucher.settled_invoices.add(invoice)
    for allocation in purchase_allocations:
        payment_allocation = PurchasePaymentAllocation(
            tenant=tenant, voucher=voucher, invoice=purchases[allocation.invoice_id], amount=allocation.amount
        )
        payment_allocation.full_clean()
        payment_allocation.save()
    post_party_entry(
        tenant=tenant, party=party, entry_date=voucher_date,
        entry_type=(
            PartyLedgerEntry.EntryType.RECEIPT if is_receipt else
            PartyLedgerEntry.EntryType.REFUND if is_refund else PartyLedgerEntry.EntryType.PAYMENT
        ),
        reference_no=voucher.voucher_number, reference_id=voucher.pk,
        debit=Decimal("0") if is_receipt else amount,
        credit=amount if is_receipt else Decimal("0"),
    )
    return voucher
