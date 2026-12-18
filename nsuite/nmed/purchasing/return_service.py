"""Supplier debit notes linked to the purchase items being returned."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id
from nsuite_core.snapshots import agency_snapshot, party_snapshot
from nsuite_core.utils.dates import financial_year_for
from nsuite_core.utils.money import round2

from nmed.billing.tax_service import calculate_purchase_line
from nmed.catalog.models import Product
from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.ledger.services import post_party_entry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import PurchaseInvoice, PurchaseItem, PurchaseReturn, PurchaseReturnItem


@dataclass(frozen=True)
class PurchaseReturnLine:
    original_item_id: UUID
    quantity: int
    free_quantity: int


def _next_debit_note_number(tenant, return_date):
    year = financial_year_for(return_date)
    sequence, _ = InvoiceSequence.objects.get_or_create(
        tenant=tenant, financial_year=year, series_type=InvoiceSequence.SeriesType.DEBIT_NOTE,
        defaults={"prefix": tenant.debit_note_prefix},
    )
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    if sequence.last_number >= 999999999:
        raise ValidationError("The debit note sequence is exhausted.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    return f"{sequence.prefix}-{year}-{sequence.last_number:04d}"


@transaction.atomic
def post_purchase_return(
    *, submission_key: UUID, invoice_id: UUID, return_date: date, reason: str,
    notes: str, lines: list[PurchaseReturnLine],
) -> PurchaseReturn:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID) or not isinstance(return_date, date) or not lines:
        raise ValidationError("A submission key, return date and at least one item are required.")
    if reason not in PurchaseReturn.ReturnReason.values:
        raise ValidationError("Invalid return reason.")
    if len({line.original_item_id for line in lines}) != len(lines):
        raise ValidationError("Each purchase item can appear only once per return.")
    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    if PurchaseReturn.objects.filter(submission_key=submission_key).exists():
        raise ValidationError("This return was already submitted. Check the returns list.")
    try:
        invoice = PurchaseInvoice.objects.select_for_update().get(pk=invoice_id, status=PurchaseInvoice.Status.FINAL)
        supplier = Party.objects.select_for_update().get(pk=invoice.supplier_id)
    except (PurchaseInvoice.DoesNotExist, Party.DoesNotExist) as exc:
        raise ValidationError("The original purchase or supplier is unavailable.") from exc
    if return_date < invoice.bill_date:
        raise ValidationError("Return date cannot precede the purchase date.")
    ids = {line.original_item_id for line in lines}
    items = {
        item.pk: item
        for item in PurchaseItem.objects.select_for_update().filter(pk__in=ids, invoice=invoice).order_by("pk")
    }
    if len(items) != len(ids) or any(item.batch_id is None for item in items.values()):
        raise ValidationError("One or more items do not belong to the purchase or have no batch.")
    batch_ids = {item.batch_id for item in items.values()}
    batches = {
        batch.pk: batch
        for batch in Batch.objects.select_for_update().filter(pk__in=batch_ids).order_by("pk")
    }
    if len(batches) != len(batch_ids):
        raise ValidationError("One or more original batches are unavailable.")

    prepared = []
    for line in lines:
        item = items[line.original_item_id]
        batch = batches[item.batch_id]
        if (
            isinstance(line.quantity, bool) or not isinstance(line.quantity, int) or line.quantity < 0
            or isinstance(line.free_quantity, bool) or not isinstance(line.free_quantity, int)
            or line.free_quantity < 0 or line.quantity + line.free_quantity == 0
        ):
            raise ValidationError("Return quantities must be non-negative integers and not both zero.")
        if item.qty <= 0 or item.unpacked_qty % item.qty:
            raise ValidationError("The original purchase unit conversion is invalid.")
        if item.free_qty and item.unpacked_free_qty % item.free_qty:
            raise ValidationError("The original free unit conversion is invalid.")
        prior = PurchaseReturnItem.objects.filter(
            original_item=item, return_invoice__status=PurchaseReturn.Status.FINAL
        ).aggregate(
            quantity=Sum("qty"), free=Sum("free_qty"), taxable=Sum("taxable_value"),
            cgst=Sum("cgst_amount"), sgst=Sum("sgst_amount"), igst=Sum("igst_amount"),
        )
        total_qty = (prior["quantity"] or 0) + line.quantity
        total_free = (prior["free"] or 0) + line.free_quantity
        if total_qty > item.qty or total_free > item.free_qty:
            raise ValidationError("Return quantity cannot exceed the original billed or free quantity.")
        unpacked_qty = line.quantity * (item.unpacked_qty // item.qty)
        unpacked_free = line.free_quantity * (item.unpacked_free_qty // item.free_qty) if item.free_qty else 0
        if unpacked_qty + unpacked_free <= 0:
            raise ValidationError("The original item has an invalid unpacked quantity.")
        if batch.current_qty < unpacked_qty + unpacked_free:
            raise ValidationError(f"Insufficient stock for batch {batch.batch_number}.")
        batch.current_qty -= unpacked_qty + unpacked_free
        amounts = {}
        for field in ("taxable", "cgst", "sgst", "igst"):
            original = getattr(item, "taxable_value" if field == "taxable" else f"{field}_amount")
            amounts[field] = round2(
                round2(original * total_qty / item.qty) - round2(prior[field] or Decimal("0"))
            )
            if amounts[field] < 0:
                raise ValidationError("Previous returns exceed the original purchase amounts.")
        prepared.append((line, item, batch, unpacked_qty, unpacked_free, amounts))

    number = _next_debit_note_number(tenant, return_date)
    totals = {
        name: sum((entry[5][key] for entry in prepared), Decimal("0"))
        for name, key in (
            ("taxable_amount", "taxable"), ("cgst_amount", "cgst"),
            ("sgst_amount", "sgst"), ("igst_amount", "igst"),
        )
    }
    net = sum(totals.values(), Decimal("0"))
    debit_note = PurchaseReturn(
        tenant=tenant, original_invoice=invoice, supplier=supplier, debit_note_date=return_date,
        debit_note_number=number,
        submission_key=submission_key, reason=reason, notes=notes, status=PurchaseReturn.Status.DRAFT,
        agency_snapshot=agency_snapshot(tenant), supplier_snapshot=party_snapshot(supplier),
        net_amount=net, **totals,
    )
    debit_note.full_clean()
    debit_note.save()
    for line, item, batch, unpacked_qty, unpacked_free, amounts in prepared:
        returned = PurchaseReturnItem(
            tenant=tenant, return_invoice=debit_note, original_item=item, batch=batch,
            product_name=item.product_name, batch_number=item.batch_number, expiry_date=item.expiry_date,
            unit_label=item.unit_label, qty=line.quantity, unpacked_qty=unpacked_qty,
            free_qty=line.free_quantity, unpacked_free_qty=unpacked_free, purchase_rate=item.purchase_rate,
            taxable_value=amounts["taxable"], gst_rate=item.gst_rate, cgst_amount=amounts["cgst"],
            sgst_amount=amounts["sgst"], igst_amount=amounts["igst"],
            line_total=sum(amounts.values(), Decimal("0")),
        )
        returned.full_clean()
        returned.save()
        StockMovement.objects.create(
            tenant=tenant, batch=batch,
            movement_type=(
                StockMovement.MovementType.EXPIRY_RETURN if reason == PurchaseReturn.ReturnReason.EXPIRY
                else StockMovement.MovementType.PURCHASE_RETURN
            ),
            qty_change=-(unpacked_qty + unpacked_free), reference_id=debit_note.pk,
            reference_type="PurchaseReturn", reference_number=debit_note.debit_note_number,
        )
    for batch in batches.values():
        batch.save(update_fields=["current_qty", "updated_at"])
    debit_note.status = PurchaseReturn.Status.FINAL
    debit_note.save(update_fields=["status", "updated_at"])
    if net:
        post_party_entry(
            tenant=tenant, party=supplier, entry_date=return_date,
            entry_type=PartyLedgerEntry.EntryType.DEBIT_NOTE, reference_no=debit_note.debit_note_number,
            reference_id=debit_note.pk, debit=net, credit=Decimal("0"),
        )
    return debit_note


@transaction.atomic
def post_unlinked_expiry_return(
    *, submission_key: UUID, batch_id: UUID, supplier_id: UUID, return_date: date, quantity: int,
    rate: Decimal, discount_pct: Decimal, gst_rate: Decimal, invoice_type: str, notes: str,
) -> PurchaseReturn:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID) or not isinstance(return_date, date):
        raise ValidationError("A submission key and return date are required.")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValidationError("Return quantity must be a positive integer.")
    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    if PurchaseReturn.objects.filter(submission_key=submission_key).exists():
        raise ValidationError("This return was already submitted. Check the returns list.")
    try:
        supplier = Party.objects.select_for_update().get(pk=supplier_id, is_active=True)
        product_id = Batch.objects.values_list("product_id", flat=True).get(pk=batch_id)
        product = Product.objects.select_for_update().get(pk=product_id)
        batch = Batch.objects.select_for_update().get(pk=batch_id, product=product)
    except (Party.DoesNotExist, Product.DoesNotExist, Batch.DoesNotExist) as exc:
        raise ValidationError("The selected supplier or batch is unavailable.") from exc
    if not supplier.is_supplier:
        raise ValidationError("The selected party is not a supplier.")
    if batch.expiry_date >= timezone.localdate():
        raise ValidationError("This batch has not expired.")
    if return_date <= batch.expiry_date:
        raise ValidationError("Expiry return date must be after the batch expiry date.")
    if product.manufacturer.tenant_id != tenant.pk or (
        product.hsn_id and product.hsn.tenant_id != tenant.pk
    ):
        raise ValidationError("A product has a cross-agency manufacturer or HSN.")
    try:
        amounts = calculate_purchase_line(
            qty=quantity, rate=rate, discount_pct=discount_pct, gst_rate=gst_rate,
            invoice_type=invoice_type, seller_state=tenant.state_code, buyer_state=supplier.state_code,
            buyer_gstin=supplier.gstin, rate_inclusive=False,
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if batch.current_qty < quantity:
        raise ValidationError("Insufficient stock in the selected batch.")
    note = PurchaseReturn(
        tenant=tenant, supplier=supplier, debit_note_date=return_date,
        debit_note_number=_next_debit_note_number(tenant, return_date), submission_key=submission_key,
        reason=PurchaseReturn.ReturnReason.EXPIRY, notes=notes, status=PurchaseReturn.Status.DRAFT,
        agency_snapshot=agency_snapshot(tenant), supplier_snapshot=party_snapshot(supplier),
        taxable_amount=amounts.taxable, cgst_amount=amounts.cgst, sgst_amount=amounts.sgst,
        igst_amount=amounts.igst, net_amount=amounts.total,
    )
    note.full_clean()
    note.save()
    item = PurchaseReturnItem(
        tenant=tenant, return_invoice=note, batch=batch, product_name=product.name,
        batch_number=batch.batch_number, expiry_date=batch.expiry_date, unit_label=product.display_unit,
        qty=quantity, unpacked_qty=quantity, purchase_rate=rate,
        taxable_value=amounts.taxable, gst_rate=amounts.gst_rate, cgst_amount=amounts.cgst,
        sgst_amount=amounts.sgst, igst_amount=amounts.igst, line_total=amounts.total,
    )
    item.full_clean()
    item.save()
    batch.current_qty -= quantity
    batch.save(update_fields=["current_qty", "updated_at"])
    StockMovement.objects.create(
        tenant=tenant, batch=batch, movement_type=StockMovement.MovementType.EXPIRY_RETURN,
        qty_change=-quantity, reference_id=note.pk, reference_type="PurchaseReturn",
        reference_number=note.debit_note_number,
    )
    note.status = PurchaseReturn.Status.FINAL
    note.save(update_fields=["status", "updated_at"])
    if amounts.total:
        post_party_entry(
            tenant=tenant, party=supplier, entry_date=return_date, entry_type=PartyLedgerEntry.EntryType.DEBIT_NOTE,
            reference_no=note.debit_note_number, reference_id=note.pk, debit=amounts.total, credit=Decimal("0"),
        )
    return note
