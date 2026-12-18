from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id

from nmed.catalog.models import Product
from nmed.tenants.models import Tenant

from .models import Batch, QuarantinedStock, StockMovement


@transaction.atomic
def update_batch_sale_rate(*, batch_id, sale_rate):
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(sale_rate, Decimal) or not sale_rate.is_finite() or sale_rate < 0:
        raise ValidationError("Sale rate must be a non-negative decimal amount.")
    Tenant.objects.select_for_update().get(pk=tenant_id)
    try:
        batch = Batch.objects.select_for_update().select_related("product").get(pk=batch_id)
    except Batch.DoesNotExist as exc:
        raise ValidationError("The selected batch is unavailable.") from exc
    Batch._meta.get_field("sale_rate").clean(sale_rate, None)
    batch.sale_rate = sale_rate
    batch.save(update_fields=["sale_rate", "updated_at"])
    return batch


@transaction.atomic
def receive_opening_stock(
    *,
    submission_key: UUID,
    product_id,
    batch_number: str,
    expiry_date: date,
    mrp: Decimal,
    purchase_rate: Decimal,
    sale_rate: Decimal,
    quantity: int,
) -> Batch:
    """Record an opening balance in the product's stocked unit, with an auditable movement."""
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    if not isinstance(submission_key, UUID):
        raise ValidationError("A valid opening-stock submission key is required.")
    if not batch_number or not batch_number.strip():
        raise ValidationError("Batch number is required.")
    if not isinstance(expiry_date, date):
        raise ValidationError("A valid expiry date is required.")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise ValidationError("Opening quantity must be a positive integer.")
    for label, amount in (("MRP", mrp), ("Purchase rate", purchase_rate), ("Sale rate", sale_rate)):
        if not isinstance(amount, Decimal) or not amount.is_finite() or amount < 0:
            raise ValidationError(f"{label} must be a non-negative decimal amount.")

    Tenant.objects.select_for_update().get(pk=tenant_id)
    if StockMovement.objects.filter(reference_type="OpeningStock", reference_id=submission_key).exists():
        raise ValidationError("This opening stock was already submitted. Check the inventory.")
    try:
        product = Product.objects.select_for_update().get(pk=product_id, is_active=True)
    except Product.DoesNotExist as exc:
        raise ValidationError("The selected product is unavailable.") from exc
    if product.is_composite:
        raise ValidationError("Opening stock cannot be entered for composite items; enter stock for its component items.")
    batch_number = batch_number.strip()
    batch = Batch.objects.select_for_update().filter(
        product=product, batch_number=batch_number, mrp=mrp
    ).first()
    if batch is None:
        batch = Batch(
            tenant_id=product.tenant_id,
            product=product,
            batch_number=batch_number,
            expiry_date=expiry_date,
            mrp=mrp,
            purchase_rate=purchase_rate,
            sale_rate=sale_rate,
            current_qty=0,
        )
    elif (
        batch.expiry_date != expiry_date
        or batch.purchase_rate != purchase_rate
        or batch.sale_rate != sale_rate
    ):
        raise ValidationError(
            "The existing batch has a different expiry or rate; verify the batch details."
        )
    batch.current_qty += quantity
    batch.full_clean()
    batch.save()
    StockMovement.objects.create(
        tenant_id=product.tenant_id,
        batch=batch,
        movement_type=StockMovement.MovementType.OPENING,
        qty_change=quantity,
        reference_id=submission_key,
        reference_type="OpeningStock",
    )
    return batch


@transaction.atomic
def release_quarantined_stock(quarantine_id) -> QuarantinedStock:
    tenant_id = get_current_tenant_id()
    if tenant_id is None:
        raise RuntimeError("Tenant context is not set.")
    Tenant.objects.select_for_update().get(pk=tenant_id)
    try:
        quarantine = QuarantinedStock.objects.select_for_update().get(pk=quarantine_id)
        batch = Batch.objects.select_for_update().get(pk=quarantine.batch_id)
    except (QuarantinedStock.DoesNotExist, Batch.DoesNotExist) as exc:
        raise ValidationError("The quarantined stock is unavailable.") from exc
    if quarantine.released_at is not None:
        raise ValidationError("This stock has already been released.")
    if batch.quarantine or batch.expiry_date < timezone.localdate():
        raise ValidationError("Expired or quarantined batches cannot be released for sale.")
    batch.current_qty += quarantine.quantity
    batch.save(update_fields=["current_qty", "updated_at"])
    quarantine.released_at = timezone.now()
    quarantine.save(update_fields=["released_at", "updated_at"])
    StockMovement.objects.create(
        tenant_id=tenant_id, batch=batch, movement_type=StockMovement.MovementType.QUARANTINE_RELEASE,
        qty_change=quarantine.quantity, reference_id=quarantine.pk, reference_type="QuarantineRelease",
    )
    return quarantine
