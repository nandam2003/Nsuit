"""Atomic sales posting and stock deduction."""
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id
from nsuite_core.snapshots import agency_snapshot, party_snapshot
from nsuite_core.utils.dates import financial_year_for, fy_start, validate_bill_date
from nsuite_core.utils.money import round2

from nmed.catalog.models import Product, ProductComponent
from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.ledger.services import party_current_balance, post_party_entry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import SalesInvoice, SalesItem, SalesItemConsumption
from .tax_service import SalesLineAmounts, calculate_sales_line, round_invoice_total


@dataclass(frozen=True)
class SalesLine:
    quantity: int
    free_quantity: int
    rate: Decimal
    discount_pct: Decimal
    batch_id: UUID | None = None
    product_id: UUID | None = None


@dataclass(frozen=True)
class InvoiceAmounts:
    gross: Decimal
    line_discount: Decimal
    bill_discount: Decimal
    taxable: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    net: Decimal
    round_off: Decimal
    lines: tuple[SalesLineAmounts, ...]


def _allocate_discount(taxables: list[Decimal], discount: Decimal) -> list[Decimal]:
    if not discount:
        return [Decimal("0.00")] * len(taxables)
    total = sum(taxables, Decimal("0"))
    exact = [discount * taxable / total for taxable in taxables]
    allocated = [value.quantize(Decimal("0.01"), rounding=ROUND_DOWN) for value in exact]
    remaining = int((discount - sum(allocated, Decimal("0"))) * 100)
    order = sorted(range(len(exact)), key=lambda index: (-(exact[index] - allocated[index]), index))
    for index in order[:remaining]:
        allocated[index] += Decimal("0.01")
    return allocated


def calculate_invoice_amounts(
    *, lines: list[SalesLineAmounts], bill_discount_pct: Decimal, freight: Decimal,
    adjustment: Decimal, invoice_type: str, seller_state: str, buyer_state: str, buyer_gstin: str,
) -> InvoiceAmounts:
    if not lines:
        raise ValueError("At least one invoice line is required.")
    for label, amount in (("Bill discount", bill_discount_pct), ("Freight", freight), ("Adjustment", adjustment)):
        if not isinstance(amount, Decimal) or not amount.is_finite():
            raise ValueError(f"{label} must be a finite decimal.")
    if not 0 <= bill_discount_pct <= 100 or freight < 0:
        raise ValueError("Bill discount must be between 0 and 100 and freight cannot be negative.")
    if any(value != round2(value) for value in (bill_discount_pct, freight, adjustment)):
        raise ValueError("Bill discount, freight and adjustment must have at most two decimal places.")
    taxables = [line.taxable for line in lines]
    bill_discount = round2(sum(taxables, Decimal("0")) * bill_discount_pct / Decimal("100"))
    allocations = _allocate_discount(taxables, bill_discount)
    adjusted = tuple(
        calculate_sales_line(
            qty=1, rate=line.taxable - allocated, discount_pct=Decimal("0"), gst_rate=line.gst_rate,
            invoice_type=invoice_type, seller_state=seller_state, buyer_state=buyer_state, buyer_gstin=buyer_gstin,
        )
        for line, allocated in zip(lines, allocations, strict=True)
    )
    subtotal = sum((line.total for line in adjusted), Decimal("0")) + freight + adjustment
    if subtotal < 0:
        raise ValueError("Invoice total cannot be negative.")
    net, round_off = round_invoice_total(subtotal)
    return InvoiceAmounts(
        gross=sum((line.gross for line in lines), Decimal("0")),
        line_discount=sum((line.discount for line in lines), Decimal("0")),
        bill_discount=bill_discount,
        taxable=sum((line.taxable for line in adjusted), Decimal("0")),
        cgst=sum((line.cgst for line in adjusted), Decimal("0")),
        sgst=sum((line.sgst for line in adjusted), Decimal("0")),
        igst=sum((line.igst for line in adjusted), Decimal("0")),
        net=net, round_off=round_off, lines=adjusted,
    )


@transaction.atomic
def post_sale(
    *,
    submission_key: UUID,
    customer_id: UUID,
    bill_date: date,
    invoice_type: str,
    payment_mode: str,
    lines: list[SalesLine],
    bill_discount_pct: Decimal = Decimal("0"),
    freight: Decimal = Decimal("0"),
    adjustment: Decimal = Decimal("0"),
    message: str = "",
) -> SalesInvoice:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID):
        raise ValidationError("A valid invoice submission key is required.")
    if not isinstance(bill_date, date) or not lines:
        raise ValidationError("Invoice date and at least one item are required.")
    if invoice_type not in SalesInvoice.InvoiceType.values or payment_mode not in SalesInvoice.PaymentMode.values:
        raise ValidationError("Invalid invoice type or payment mode.")
    for label, amount in (("Bill discount", bill_discount_pct), ("Freight", freight), ("Adjustment", adjustment)):
        if not isinstance(amount, Decimal) or not amount.is_finite():
            raise ValidationError(f"{label} must be a finite decimal.")
    if not 0 <= bill_discount_pct <= 100 or freight < 0:
        raise ValidationError("Bill discount must be between 0 and 100 and freight cannot be negative.")
    if any(value != round2(value) for value in (bill_discount_pct, freight, adjustment)):
        raise ValidationError("Bill discount, freight and adjustment must have at most two decimal places.")

    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    if SalesInvoice.objects.filter(submission_key=submission_key).exists():
        raise ValidationError("This invoice was already submitted. Check the sales invoice list.")
    try:
        customer = Party.objects.select_for_update().get(pk=customer_id, is_active=True)
    except Party.DoesNotExist as exc:
        raise ValidationError("The selected customer is unavailable.") from exc
    if not customer.is_customer:
        raise ValidationError("The selected party is not a customer.")

    batch_ids = {line.batch_id for line in lines if line.batch_id is not None}
    batch_products = dict(Batch.objects.filter(pk__in=batch_ids).values_list("pk", "product_id"))
    if len(batch_products) != len(batch_ids):
        raise ValidationError("One or more selected batches are unavailable.")

    explicit_product_ids = {line.product_id for line in lines if line.product_id is not None}
    for line in lines:
        if line.product_id is None and line.batch_id is None:
            raise ValidationError("Each sales line must specify a product or batch.")

    direct_product_ids = explicit_product_ids | set(batch_products.values())
    component_ids = set(
        ProductComponent.objects.filter(parent_id__in=direct_product_ids).values_list("component_id", flat=True)
    )
    all_product_ids = direct_product_ids | component_ids
    products = {
        product.pk: product
        for product in Product.objects.select_for_update(of=("self",))
        .select_related("manufacturer", "hsn")
        .filter(pk__in=all_product_ids)
        .order_by("pk")
    }
    if not direct_product_ids.issubset(products.keys()):
        raise ValidationError("One or more selected products are unavailable.")

    components_by_parent: dict[UUID, list[ProductComponent]] = {}
    for comp in ProductComponent.objects.filter(parent_id__in=direct_product_ids).order_by("pk"):
        components_by_parent.setdefault(comp.parent_id, []).append(comp)

    today = timezone.localdate()
    current_fy_start = fy_start(financial_year_for(today))
    latest_bill_date = SalesInvoice.objects.filter(
        status=SalesInvoice.Status.FINAL,
        bill_date__gte=current_fy_start,
        bill_date__lte=today,
    ).aggregate(latest=Max("bill_date"))["latest"]
    try:
        validate_bill_date(
            bill_date,
            today=today,
            latest_date=latest_bill_date,
            label="Bill date",
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    fefo_product_ids = {
        comp.component_id
        for pid, comps in components_by_parent.items()
        if len(comps) > 1
        for comp in comps
    }
    from django.db.models import Q

    batch_query = Q(pk__in=batch_ids)
    if fefo_product_ids:
        batch_query |= Q(
            product_id__in=fefo_product_ids,
            current_qty__gt=0,
            quarantine=False,
            expiry_date__gte=today,
        )
    locked_batches = list(Batch.objects.select_for_update().filter(batch_query).order_by("pk"))
    batches = {batch.pk: batch for batch in locked_batches}
    if len(batch_ids - batches.keys()) > 0:
        raise ValidationError("One or more selected batches are unavailable.")

    fefo_batches_by_product: dict[UUID, list[Batch]] = {}
    for batch in sorted(locked_batches, key=lambda b: (b.expiry_date, b.batch_number, str(b.pk))):
        if batch.current_qty > 0 and not batch.quarantine and batch.expiry_date >= today:
            fefo_batches_by_product.setdefault(batch.product_id, []).append(batch)

    prepared = []
    modified_batches: dict[UUID, Batch] = {}
    for line in lines:
        if isinstance(line.free_quantity, bool) or not isinstance(line.free_quantity, int) or line.free_quantity < 0:
            raise ValidationError("Free quantity must be a non-negative integer.")
        if isinstance(line.quantity, bool) or not isinstance(line.quantity, int) or line.quantity <= 0:
            raise ValidationError("Quantity must be a positive integer.")

        if line.product_id is not None:
            product = products[line.product_id]
        else:
            product = products[batch_products[line.batch_id]]

        if not product.is_active:
            raise ValidationError(f"Product '{product.name}' is inactive.")
        if product.manufacturer.tenant_id != tenant.pk or (
            product.hsn_id and product.hsn.tenant_id != tenant.pk
        ):
            raise ValidationError("A product has a cross-agency manufacturer or HSN.")

        try:
            amounts = calculate_sales_line(
                qty=line.quantity,
                rate=line.rate,
                discount_pct=line.discount_pct,
                gst_rate=product.gst_rate,
                invoice_type=invoice_type,
                seller_state=tenant.state_code,
                buyer_state=customer.state_code,
                buyer_gstin=customer.gstin,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        consumptions: list[tuple[Batch, int]] = []
        if not product.is_composite:
            if line.batch_id is None:
                raise ValidationError(f"Select a batch for '{product.name}'.")
            batch = batches[line.batch_id]
            if batch.product_id != product.pk:
                raise ValidationError(f"Selected batch does not belong to '{product.name}'.")
            if batch.quarantine or batch.expiry_date < today:
                raise ValidationError("An item is quarantined or expired.")
            total_needed = line.quantity + line.free_quantity
            if batch.current_qty < total_needed:
                raise ValidationError(f"Insufficient stock for batch {batch.batch_number}.")
            batch.current_qty -= total_needed
            modified_batches[batch.pk] = batch
            consumptions.append((batch, total_needed))
            unpacked_qty = line.quantity
            unpacked_free = line.free_quantity
            snap_batch = batch
            snap_batch_no = batch.batch_number
            snap_expiry = batch.expiry_date
            snap_mrp = batch.mrp
        else:
            comps = components_by_parent.get(product.pk, [])
            if not comps:
                raise ValidationError(f"Composite item '{product.name}' has no components configured.")
            if len(comps) == 1:
                comp = comps[0]
                comp_product = products[comp.component_id]
                if not comp_product.is_active or comp_product.is_composite:
                    raise ValidationError(f"Component '{comp_product.name}' is unavailable.")
                if line.batch_id is None:
                    raise ValidationError(f"Select a batch of '{comp_product.name}' for '{product.name}'.")
                batch = batches[line.batch_id]
                if batch.product_id != comp.component_id:
                    raise ValidationError(f"Selected batch does not belong to '{comp_product.name}'.")
                if batch.quarantine or batch.expiry_date < today:
                    raise ValidationError("An item is quarantined or expired.")
                unpacked_qty = line.quantity * comp.quantity
                unpacked_free = line.free_quantity * comp.quantity
                total_needed = unpacked_qty + unpacked_free
                if batch.current_qty < total_needed:
                    raise ValidationError(f"Insufficient stock for batch {batch.batch_number}.")
                batch.current_qty -= total_needed
                modified_batches[batch.pk] = batch
                consumptions.append((batch, total_needed))
                snap_batch = batch
                snap_batch_no = batch.batch_number
                snap_expiry = batch.expiry_date
                snap_mrp = batch.mrp * comp.quantity
            else:
                total_packs = line.quantity + line.free_quantity
                for comp in comps:
                    comp_product = products[comp.component_id]
                    if not comp_product.is_active or comp_product.is_composite:
                        raise ValidationError(f"Component '{comp_product.name}' is unavailable.")
                    needed = total_packs * comp.quantity
                    for batch in fefo_batches_by_product.get(comp.component_id, []):
                        if needed <= 0:
                            break
                        if batch.current_qty <= 0:
                            continue
                        take = min(batch.current_qty, needed)
                        batch.current_qty -= take
                        needed -= take
                        modified_batches[batch.pk] = batch
                        consumptions.append((batch, take))
                    if needed > 0:
                        raise ValidationError(f"Insufficient stock for component '{comp_product.name}'.")
                unpacked_qty = line.quantity
                unpacked_free = line.free_quantity
                snap_batch = None
                snap_batch_no = "KIT"
                snap_expiry = min(b.expiry_date for b, _ in consumptions)
                snap_mrp = Decimal("0.00")

        prepared.append(
            (line, product, amounts, consumptions, unpacked_qty, unpacked_free, snap_batch, snap_batch_no, snap_expiry, snap_mrp)
        )

    try:
        amounts = calculate_invoice_amounts(
            lines=[item[2] for item in prepared], bill_discount_pct=bill_discount_pct,
            freight=freight, adjustment=adjustment, invoice_type=invoice_type,
            seller_state=tenant.state_code, buyer_state=customer.state_code, buyer_gstin=customer.gstin,
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if (
        tenant.enforce_credit_limit
        and payment_mode == SalesInvoice.PaymentMode.CREDIT
        and customer.credit_limit > 0
    ):
        projected_balance = party_current_balance(customer, as_of=today) + amounts.net
        if projected_balance > customer.credit_limit:
            raise ValidationError(
                f"Credit limit exceeded for {customer.name}: projected balance "
                f"₹{projected_balance:.2f} exceeds limit ₹{customer.credit_limit:.2f}."
            )
    year = financial_year_for(bill_date)
    sequence, _ = InvoiceSequence.objects.get_or_create(
        tenant=tenant, financial_year=year, series_type=InvoiceSequence.SeriesType.SALE,
        defaults={"prefix": tenant.invoice_prefix},
    )
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    if sequence.last_number >= 999999999:
        raise ValidationError("The sales invoice sequence is exhausted.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    invoice = SalesInvoice(
        tenant=tenant, customer=customer, bill_date=bill_date, submission_key=submission_key,
        bill_number=f"{sequence.prefix}-{year}-{sequence.last_number:04d}",
        invoice_type=invoice_type, payment_mode=payment_mode, status=SalesInvoice.Status.DRAFT,
        bill_discount_pct=bill_discount_pct, bill_discount_amount=amounts.bill_discount,
        gross_amount=amounts.gross, line_discount_total=amounts.line_discount,
        total_discount=amounts.line_discount + amounts.bill_discount,
        taxable_amount=amounts.taxable, cgst_amount=amounts.cgst,
        sgst_amount=amounts.sgst, igst_amount=amounts.igst,
        freight_amount=freight, adjustment_amount=adjustment, net_amount=amounts.net, round_off=amounts.round_off,
        total_items=len(lines), total_units=sum(line.quantity + line.free_quantity for line in lines),
        message=message,
        agency_snapshot=agency_snapshot(tenant), customer_snapshot=party_snapshot(customer),
    )
    invoice.full_clean()
    invoice.save()
    for (line, product, _orig, consumptions, unpacked_qty, unpacked_free, snap_batch, snap_batch_no, snap_expiry, snap_mrp), item_amounts in zip(prepared, amounts.lines, strict=True):
        item = SalesItem(
            tenant=tenant, invoice=invoice, product=product, batch=snap_batch, product_name=product.name,
            mfr_code=product.manufacturer.short_code, hsn_code=product.hsn.code if product.hsn_id else "",
            pack_display=product.pack_display, unit_label=product.display_unit,
            batch_number=snap_batch_no, expiry_date=snap_expiry,
            mrp=snap_mrp, qty=line.quantity, free_qty=line.free_quantity,
            unpacked_qty=unpacked_qty, unpacked_free_qty=unpacked_free, rate=line.rate,
            discount_pct=line.discount_pct, discount_amount=_orig.discount, taxable_value=item_amounts.taxable,
            gst_rate=item_amounts.gst_rate, cgst_amount=item_amounts.cgst, sgst_amount=item_amounts.sgst,
            igst_amount=item_amounts.igst, line_total=item_amounts.total,
        )
        item.full_clean()
        item.save()
        for batch, deducted in consumptions:
            SalesItemConsumption.objects.create(
                tenant=tenant, sales_item=item, batch=batch, qty_deducted=deducted,
            )
            StockMovement.objects.create(
                tenant=tenant, batch=batch, movement_type=StockMovement.MovementType.SALE,
                qty_change=-deducted, reference_id=invoice.pk,
                reference_type="SalesInvoice", reference_number=invoice.bill_number,
            )
    for batch in modified_batches.values():
        batch.save(update_fields=["current_qty", "updated_at"])
    invoice.status = SalesInvoice.Status.FINAL
    invoice.save(update_fields=["status", "updated_at"])
    post_party_entry(
        tenant=tenant, party=customer, entry_date=bill_date, entry_type=PartyLedgerEntry.EntryType.SALE,
        reference_no=invoice.bill_number, reference_id=invoice.pk, debit=amounts.net, credit=Decimal("0"),
    )
    if payment_mode != SalesInvoice.PaymentMode.CREDIT:
        post_party_entry(
            tenant=tenant, party=customer, entry_date=bill_date,
            entry_type=PartyLedgerEntry.EntryType.RECEIPT, reference_no=invoice.bill_number,
            reference_id=invoice.pk, debit=Decimal("0"), credit=amounts.net,
        )
    return invoice
