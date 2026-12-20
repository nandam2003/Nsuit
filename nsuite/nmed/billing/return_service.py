"""Sales credit notes with explicit quarantine handling."""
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

from nmed.inventory.models import Batch, QuarantinedStock, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.ledger.services import post_party_entry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import SalesInvoice, SalesItem, SalesItemConsumption, SalesReturn, SalesReturnItem


@dataclass(frozen=True)
class ReturnLine:
    original_item_id: UUID
    quantity: int
    free_quantity: int
    quarantine: bool


@transaction.atomic
def post_sales_return(
    *, submission_key: UUID, invoice_id: UUID, return_date: date, reason: str, lines: list[ReturnLine]
) -> SalesReturn:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID) or not isinstance(return_date, date) or not lines:
        raise ValidationError("A submission key, return date and at least one item are required.")
    if len({line.original_item_id for line in lines}) != len(lines):
        raise ValidationError("Each invoice item can appear only once per return.")
    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    if SalesReturn.objects.filter(submission_key=submission_key).exists():
        raise ValidationError("This return was already submitted. Check the returns list.")
    try:
        invoice = SalesInvoice.objects.select_for_update().get(pk=invoice_id, status=SalesInvoice.Status.FINAL)
        customer = Party.objects.select_for_update().get(pk=invoice.customer_id)
    except (SalesInvoice.DoesNotExist, Party.DoesNotExist) as exc:
        raise ValidationError("The original invoice or customer is unavailable.") from exc
    if return_date < invoice.bill_date:
        raise ValidationError("Return date cannot precede the invoice date.")
    ids = {line.original_item_id for line in lines}
    items = {
        item.pk: item
        for item in SalesItem.objects.select_for_update().filter(pk__in=ids, invoice=invoice).order_by("pk")
    }
    if len(items) != len(ids):
        raise ValidationError("One or more items do not belong to the original invoice.")
    batch_ids = {item.batch_id for item in items.values() if item.batch_id is not None}
    consumptions_by_item = {}
    for cons in SalesItemConsumption.objects.filter(sales_item_id__in=ids).order_by("pk"):
        consumptions_by_item.setdefault(cons.sales_item_id, []).append(cons)
        batch_ids.add(cons.batch_id)
    batches = {
        batch.pk: batch
        for batch in Batch.objects.select_for_update().filter(pk__in=batch_ids).order_by("pk")
    }
    if len(batches) != len(batch_ids):
        raise ValidationError("One or more original batches are unavailable.")

    prepared = []
    for line in lines:
        item = items[line.original_item_id]
        if (
            isinstance(line.quantity, bool) or not isinstance(line.quantity, int) or line.quantity < 0
            or isinstance(line.free_quantity, bool) or not isinstance(line.free_quantity, int)
            or line.free_quantity < 0 or line.quantity + line.free_quantity == 0
            or not isinstance(line.quarantine, bool)
        ):
            raise ValidationError("Return quantities must be non-negative integers and not both zero.")
        if item.qty <= 0 or item.unpacked_qty % item.qty:
            raise ValidationError("The original billed unit conversion is invalid.")
        if item.free_qty and item.unpacked_free_qty % item.free_qty:
            raise ValidationError("The original free unit conversion is invalid.")
        prior = SalesReturnItem.objects.filter(
            original_item=item, return_invoice__status=SalesReturn.Status.FINAL
        ).aggregate(
            quantity=Sum("qty_returned"), free=Sum("free_qty_returned"),
            taxable=Sum("taxable_value"), cgst=Sum("cgst_amount"),
            sgst=Sum("sgst_amount"), igst=Sum("igst_amount"),
        )
        total_qty = (prior["quantity"] or 0) + line.quantity
        total_free = (prior["free"] or 0) + line.free_quantity
        if total_qty > item.qty or total_free > item.free_qty:
            raise ValidationError("Return quantity cannot exceed the original billed or free quantity.")

        unpacked_qty = line.quantity * (item.unpacked_qty // item.qty)
        unpacked_free = line.free_quantity * (item.unpacked_free_qty // item.free_qty) if item.free_qty else 0

        restore_batches: list[tuple[Batch, int]] = []
        if item.batch_id is not None:
            batch = batches[item.batch_id]
            if not line.quarantine and (batch.quarantine or batch.expiry_date < timezone.localdate()):
                raise ValidationError("Expired or quarantined stock must be returned to quarantine.")
            restore_batches.append((batch, unpacked_qty + unpacked_free))
        else:
            item_cons = consumptions_by_item.get(item.pk, [])
            if not item_cons:
                raise ValidationError("Original batch consumption details are missing for this kit.")
            total_sold_packs = item.qty + item.free_qty
            prior_ret_packs = (prior["quantity"] or 0) + (prior["free"] or 0)
            cum_ret_packs = prior_ret_packs + line.quantity + line.free_quantity
            # Cumulative telescoping allocation per consumed batch so split returns never lose units
            for cons in item_cons:
                batch = batches[cons.batch_id]
                if not line.quarantine and (batch.quarantine or batch.expiry_date < timezone.localdate()):
                    raise ValidationError("Expired or quarantined stock must be returned to quarantine.")
                cum_expected = (cons.qty_deducted * cum_ret_packs) // total_sold_packs
                prior_expected = (cons.qty_deducted * prior_ret_packs) // total_sold_packs
                qty_back = cum_expected - prior_expected
                if qty_back > 0:
                    restore_batches.append((batch, qty_back))

        amounts = {}
        for field in ("taxable", "cgst", "sgst", "igst"):
            original = getattr(item, "taxable_value" if field == "taxable" else f"{field}_amount")
            amounts[field] = round2(
                round2(original * total_qty / item.qty) - round2(prior[field] or Decimal("0"))
            )
            if amounts[field] < 0:
                raise ValidationError("Previous returns exceed the original invoice amounts.")
        prepared.append((line, item, restore_batches, unpacked_qty, unpacked_free, amounts))

    year = financial_year_for(return_date)
    sequence, _ = InvoiceSequence.objects.get_or_create(
        tenant=tenant, financial_year=year, series_type=InvoiceSequence.SeriesType.CREDIT_NOTE,
        defaults={"prefix": tenant.credit_note_prefix},
    )
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    if sequence.last_number >= 999999999:
        raise ValidationError("The credit note sequence is exhausted.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    totals = {
        name: sum((entry[5][key] for entry in prepared), Decimal("0"))
        for name, key in (
            ("taxable_amount", "taxable"), ("cgst_amount", "cgst"),
            ("sgst_amount", "sgst"), ("igst_amount", "igst"),
        )
    }
    net = sum(totals.values(), Decimal("0"))
    credit_note = SalesReturn(
        tenant=tenant, original_invoice=invoice, customer=customer, credit_note_date=return_date,
        credit_note_number=f"{sequence.prefix}-{year}-{sequence.last_number:04d}",
        submission_key=submission_key, reason=reason, status=SalesReturn.Status.DRAFT,
        agency_snapshot=agency_snapshot(tenant), customer_snapshot=party_snapshot(customer),
        net_amount=net, **totals,
    )
    credit_note.full_clean()
    credit_note.save()
    for line, item, restore_batches, unpacked_qty, unpacked_free, amounts in prepared:
        returned = SalesReturnItem(
            tenant=tenant, return_invoice=credit_note, original_item=item, batch=item.batch,
            product_name=item.product_name, batch_number=item.batch_number, expiry_date=item.expiry_date,
            unit_label=item.unit_label, qty_returned=line.quantity, unpacked_qty_returned=unpacked_qty,
            free_qty_returned=line.free_quantity, unpacked_free_qty_returned=unpacked_free,
            rate=item.rate, taxable_value=amounts["taxable"], gst_rate=item.gst_rate,
            cgst_amount=amounts["cgst"], sgst_amount=amounts["sgst"], igst_amount=amounts["igst"],
            line_total=sum(amounts.values(), Decimal("0")), quarantine_on_return=line.quarantine,
        )
        returned.full_clean()
        returned.save()
        for batch, qty in restore_batches:
            if line.quarantine:
                quarantine = QuarantinedStock(
                    tenant=tenant, batch=batch, quantity=qty, source_return_item_id=returned.pk,
                )
                quarantine.full_clean()
                quarantine.save()
                delta = 0
                notes = f"{qty} units held in quarantine"
            else:
                batch.current_qty += qty
                batch.save(update_fields=["current_qty", "updated_at"])
                delta = qty
                notes = ""
            StockMovement.objects.create(
                tenant=tenant, batch=batch, movement_type=StockMovement.MovementType.SALE_RETURN,
                qty_change=delta, reference_id=credit_note.pk, reference_type="SalesReturn",
                reference_number=credit_note.credit_note_number, notes=notes,
            )
    credit_note.status = SalesReturn.Status.FINAL
    credit_note.save(update_fields=["status", "updated_at"])
    if net:
        post_party_entry(
            tenant=tenant, party=customer, entry_date=return_date,
            entry_type=PartyLedgerEntry.EntryType.CREDIT_NOTE, reference_no=credit_note.credit_note_number,
            reference_id=credit_note.pk, debit=Decimal("0"), credit=net,
        )
    return credit_note
