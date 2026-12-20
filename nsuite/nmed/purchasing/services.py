"""Atomic purchase receiving."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id
from nsuite_core.snapshots import agency_snapshot, party_snapshot
from nsuite_core.utils.dates import financial_year_for, fy_end, fy_start, validate_bill_date
from nsuite_core.utils.money import round2, round4

from nmed.billing.tax_service import calculate_purchase_line, round_invoice_total
from nmed.catalog.models import Product, ProductComponent
from nmed.inventory.models import Batch, StockMovement
from nmed.ledger.models import PartyLedgerEntry
from nmed.ledger.services import post_party_entry
from nmed.parties.models import Party
from nmed.tenants.models import InvoiceSequence, Tenant

from .models import PurchaseInvoice, PurchaseItem


@dataclass(frozen=True)
class PurchaseLine:
    product_id: UUID
    batch_number: str
    expiry_date: date
    mrp: Decimal
    quantity: int
    free_quantity: int
    rate: Decimal
    sale_rate: Decimal
    discount_pct: Decimal
    gst_rate: Decimal


@transaction.atomic
def receive_purchase(
    *,
    supplier_id: UUID,
    bill_date: date,
    supplier_invoice_no: str,
    supplier_invoice_date: date,
    invoice_type: str,
    payment_mode: str,
    lines: list[PurchaseLine],
    rate_inclusive: bool = False,
    freight: Decimal = Decimal("0"),
    adjustment: Decimal = Decimal("0"),
) -> PurchaseInvoice:
    """Receive one complete invoice and post stock and supplier ledger atomically."""
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(bill_date, date) or not isinstance(supplier_invoice_date, date):
        raise ValidationError("Purchase and supplier invoice dates are required.")
    today = timezone.localdate()
    try:
        validate_bill_date(bill_date, today=today, label="Bill date")
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if not supplier_invoice_no or not supplier_invoice_no.strip() or len(supplier_invoice_no) > 50:
        raise ValidationError("A supplier invoice number of at most 50 characters is required.")
    if invoice_type not in PurchaseInvoice.InvoiceType.values:
        raise ValidationError("Invalid invoice type.")
    if payment_mode not in PurchaseInvoice.PaymentMode.values:
        raise ValidationError("Invalid payment mode.")
    if not lines:
        raise ValidationError("At least one purchase line is required.")
    for label, amount in (("Freight", freight), ("Adjustment", adjustment)):
        if not isinstance(amount, Decimal) or not amount.is_finite() or amount != round2(amount):
            raise ValidationError(f"{label} must be a finite decimal with at most two decimal places.")
    if freight < 0:
        raise ValidationError("Freight cannot be negative.")

    tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
    try:
        supplier = Party.objects.select_for_update().get(pk=supplier_id, is_active=True)
    except Party.DoesNotExist as exc:
        raise ValidationError("The selected supplier is unavailable.") from exc
    if not supplier.is_supplier:
        raise ValidationError("The selected party is not a supplier.")
    supplier_year = financial_year_for(supplier_invoice_date)
    if PurchaseInvoice.objects.filter(
        supplier=supplier,
        supplier_invoice_no__iexact=supplier_invoice_no.strip(),
        supplier_invoice_date__gte=fy_start(supplier_year),
        supplier_invoice_date__lte=fy_end(supplier_year),
    ).exclude(status=PurchaseInvoice.Status.CANCELLED).exists():
        raise ValidationError("This supplier invoice number has already been received in its financial year.")

    product_ids = {line.product_id for line in lines}
    component_ids = set(
        ProductComponent.objects.filter(parent_id__in=product_ids).values_list("component_id", flat=True)
    )
    all_product_ids = product_ids | component_ids
    products = {
        product.pk: product
        for product in Product.objects.select_for_update(of=("self",))
        .select_related("manufacturer", "hsn")
        .filter(pk__in=all_product_ids, is_active=True)
        .order_by("pk")
    }
    if not product_ids.issubset(products.keys()):
        raise ValidationError("One or more selected products are unavailable.")

    components_by_parent: dict[UUID, list[ProductComponent]] = {}
    for comp in ProductComponent.objects.filter(parent_id__in=product_ids).order_by("pk"):
        components_by_parent.setdefault(comp.parent_id, []).append(comp)

    prepared = []
    for line in lines:
        product = products[line.product_id]
        if product.manufacturer.tenant_id != tenant.pk or (
            product.hsn_id and product.hsn.tenant_id != tenant.pk
        ):
            raise ValidationError("A product has a cross-agency manufacturer or HSN.")
        if not line.batch_number or not line.batch_number.strip() or len(line.batch_number) > 50:
            raise ValidationError("Batch number is required and must be at most 50 characters.")
        if not isinstance(line.expiry_date, date):
            raise ValidationError("A valid expiry date is required.")
        if isinstance(line.free_quantity, bool) or not isinstance(line.free_quantity, int) or line.free_quantity < 0:
            raise ValidationError("Free quantity must be a non-negative integer.")
        for label, amount in (("MRP", line.mrp), ("Sale rate", line.sale_rate)):
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
                raise ValidationError(f"{label} must be a non-negative decimal amount.")
        try:
            amounts = calculate_purchase_line(
                qty=line.quantity,
                rate=line.rate,
                discount_pct=line.discount_pct,
                gst_rate=line.gst_rate,
                invoice_type=invoice_type,
                seller_state=tenant.state_code,
                buyer_state=supplier.state_code,
                buyer_gstin=supplier.gstin,
                rate_inclusive=rate_inclusive,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        if product.is_composite:
            comps = components_by_parent.get(product.pk, [])
            if len(comps) != 1:
                raise ValidationError(
                    f"Composite item '{product.name}' has {len(comps)} components; "
                    "only single-component packs can be purchased directly."
                )
            comp = comps[0]
            stock_product = products.get(comp.component_id)
            if stock_product is None or stock_product.is_composite:
                raise ValidationError(f"Component of '{product.name}' is unavailable or inactive.")
            pack_mult = comp.quantity
            unpacked_qty = line.quantity * pack_mult
            unpacked_free = line.free_quantity * pack_mult
            unit_mrp = round2(line.mrp / pack_mult)
            unit_sale_rate = round4(line.sale_rate / pack_mult)
            if line.sale_rate > 0 and unit_sale_rate == 0:
                raise ValidationError("Sale rate is too small to represent per component unit.")
        else:
            stock_product = product
            unpacked_qty = line.quantity
            unpacked_free = line.free_quantity
            unit_mrp = round2(line.mrp)
            unit_sale_rate = round4(line.sale_rate)

        Batch._meta.get_field("mrp").clean(unit_mrp, None)
        Batch._meta.get_field("sale_rate").clean(unit_sale_rate, None)
        prepared.append((line, product, stock_product, amounts, unpacked_qty, unpacked_free, unit_mrp, unit_sale_rate))

    year = financial_year_for(bill_date)
    sequence, _ = InvoiceSequence.objects.get_or_create(
        tenant=tenant, financial_year=year, series_type=InvoiceSequence.SeriesType.PURCHASE,
        defaults={"prefix": tenant.purchase_prefix},
    )
    sequence = InvoiceSequence.objects.select_for_update().get(pk=sequence.pk)
    if sequence.last_number >= 999999999:
        raise ValidationError("The purchase invoice sequence is exhausted.")
    sequence.last_number += 1
    sequence.save(update_fields=["last_number"])
    number = f"{sequence.prefix}-{year}-{sequence.last_number:04d}"

    totals = {
        "gross_amount": sum((a.gross for _, _, _, a, *_ in prepared), Decimal("0")),
        "total_discount": sum((a.discount for _, _, _, a, *_ in prepared), Decimal("0")),
        "taxable_amount": sum((a.taxable for _, _, _, a, *_ in prepared), Decimal("0")),
        "cgst_amount": sum((a.cgst for _, _, _, a, *_ in prepared), Decimal("0")),
        "sgst_amount": sum((a.sgst for _, _, _, a, *_ in prepared), Decimal("0")),
        "igst_amount": sum((a.igst for _, _, _, a, *_ in prepared), Decimal("0")),
    }
    subtotal = sum((a.total for _, _, _, a, *_ in prepared), Decimal("0")) + freight + adjustment
    if subtotal < 0:
        raise ValidationError("Purchase total cannot be negative.")
    net, round_off = round_invoice_total(subtotal)
    invoice = PurchaseInvoice(
        tenant=tenant, supplier=supplier, bill_date=bill_date,
        supplier_invoice_no=supplier_invoice_no.strip(), supplier_invoice_date=supplier_invoice_date,
        bill_number=number, invoice_type=invoice_type, payment_mode=payment_mode,
        purchase_rate_inclusive=rate_inclusive, status=PurchaseInvoice.Status.DRAFT,
        freight_amount=freight, adjustment_amount=adjustment, net_amount=net, round_off=round_off,
        agency_snapshot=agency_snapshot(tenant),
        supplier_snapshot=party_snapshot(supplier), **totals,
    )
    invoice.full_clean()
    invoice.save()

    for line, product, stock_product, amounts, unpacked_qty, unpacked_free, unit_mrp, unit_sale_rate in prepared:
        batch_number = line.batch_number.strip()
        batch = Batch.objects.select_for_update().filter(
            product=stock_product, batch_number=batch_number, mrp=unit_mrp
        ).first()
        if batch is None:
            batch = Batch(
                tenant=tenant, product=stock_product, batch_number=batch_number, expiry_date=line.expiry_date,
                mrp=unit_mrp, purchase_rate=Decimal("0"), sale_rate=unit_sale_rate, current_qty=0,
            )
        elif batch.expiry_date != line.expiry_date:
            raise ValidationError("An existing batch has a different expiry date.")
        added = unpacked_qty + unpacked_free
        batch.purchase_rate = round4(
            (batch.purchase_rate * batch.current_qty + amounts.taxable) / (batch.current_qty + added)
        )
        batch.sale_rate = unit_sale_rate
        batch.current_qty += added
        batch.full_clean()
        batch.save()
        item = PurchaseItem(
            tenant=tenant, invoice=invoice, batch=batch, product_name=product.name,
            mfr_code=product.manufacturer.short_code, hsn_code=product.hsn.code if product.hsn_id else "",
            pack_display=product.pack_display, unit_label=product.display_unit,
            batch_number=batch.batch_number, expiry_date=batch.expiry_date,
            mrp=round2(line.mrp), qty=line.quantity, free_qty=line.free_quantity,
            unpacked_qty=unpacked_qty, unpacked_free_qty=unpacked_free, purchase_rate=line.rate,
            discount_pct=line.discount_pct, discount_amount=amounts.discount, taxable_value=amounts.taxable,
            gst_rate=amounts.gst_rate, cgst_amount=amounts.cgst, sgst_amount=amounts.sgst,
            igst_amount=amounts.igst, line_total=amounts.total,
        )
        item.full_clean()
        item.save()
        StockMovement.objects.create(
            tenant=tenant, batch=batch, movement_type=StockMovement.MovementType.PURCHASE,
            qty_change=added, reference_id=invoice.pk, reference_type="PurchaseInvoice",
            reference_number=invoice.bill_number,
        )

    invoice.status = PurchaseInvoice.Status.FINAL
    invoice.save(update_fields=["status", "updated_at"])
    post_party_entry(
        tenant=tenant, party=supplier, entry_date=invoice.bill_date,
        reference_no=invoice.bill_number, reference_id=invoice.pk,
        entry_type=PartyLedgerEntry.EntryType.PURCHASE, debit=Decimal("0"), credit=net,
    )
    if payment_mode != PurchaseInvoice.PaymentMode.CREDIT:
        post_party_entry(
            tenant=tenant, party=supplier, entry_date=invoice.bill_date,
            reference_no=invoice.bill_number, reference_id=invoice.pk,
            entry_type=PartyLedgerEntry.EntryType.PAYMENT, debit=net, credit=Decimal("0"),
        )
    return invoice
