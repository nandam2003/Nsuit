"""Sales-velocity reorder suggestions for active standard inventory items."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import F, Sum
from django.utils import timezone
from nsuite_core.utils.money import round2

from nmed.billing.models import SalesInvoice, SalesItemConsumption, SalesReturn, SalesReturnItem
from nmed.catalog.models import Product

from .models import Batch


@dataclass(frozen=True)
class ReorderSuggestion:
    product: Product
    sellable_qty: int
    net_sold_qty: int
    avg_daily_sales: Decimal
    days_of_cover: Decimal | None
    target_stock: int
    suggested_qty: int
    urgency: str
    reason: str


_URGENCY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}


def reorder_suggestions(
    tenant_id,
    *,
    lookback_days: int = 30,
    cover_days: int = 30,
    today: date | None = None,
) -> list[ReorderSuggestion]:
    """Compute velocity-based reorder suggestions using only tenant-scoped aggregates.

    Captures direct sales, free/scheme units, single-component box sales, and
    multi-component kit component deductions via `SalesItemConsumption`, less
    finalized non-kit sales returns in the same lookback window.
    """
    if lookback_days <= 0 or cover_days <= 0:
        raise ValueError("Lookback days and target cover days must be positive integers.")
    today = today or timezone.localdate()
    start_date = today - timedelta(days=lookback_days - 1)

    products = list(
        Product.objects.filter(tenant_id=tenant_id, is_active=True, is_composite=False)
        .select_related("manufacturer")
        .order_by("name", "pk")
    )
    if not products:
        return []

    sellable_map = dict(
        Batch.objects.filter(
            tenant_id=tenant_id,
            product__is_active=True,
            product__is_composite=False,
            current_qty__gt=0,
            quarantine=False,
            expiry_date__gte=today,
        )
        .values("product_id")
        .annotate(total=Sum("current_qty"))
        .values_list("product_id", "total")
    )

    sold_map = dict(
        SalesItemConsumption.objects.filter(
            tenant_id=tenant_id,
            sales_item__tenant_id=tenant_id,
            sales_item__invoice__tenant_id=tenant_id,
            sales_item__invoice__status=SalesInvoice.Status.FINAL,
            sales_item__invoice__bill_date__range=(start_date, today),
        )
        .values("batch__product_id")
        .annotate(total=Sum("qty_deducted"))
        .values_list("batch__product_id", "total")
    )

    returned_map = dict(
        SalesReturnItem.objects.filter(
            tenant_id=tenant_id,
            return_invoice__tenant_id=tenant_id,
            return_invoice__status=SalesReturn.Status.FINAL,
            return_invoice__credit_note_date__range=(start_date, today),
            original_item__batch__isnull=False,
        )
        .values("original_item__batch__product_id")
        .annotate(total=Sum(F("unpacked_qty_returned") + F("unpacked_free_qty_returned")))
        .values_list("original_item__batch__product_id", "total")
    )

    suggestions: list[ReorderSuggestion] = []
    lookback_dec = Decimal(lookback_days)
    cover_dec = Decimal(cover_days)

    for product in products:
        sellable_qty = sellable_map.get(product.pk, 0) or 0
        sold_qty = sold_map.get(product.pk, 0) or 0
        returned_qty = returned_map.get(product.pk, 0) or 0
        net_sold_qty = max(sold_qty - returned_qty, 0)

        if net_sold_qty > 0:
            exact_daily = Decimal(net_sold_qty) / lookback_dec
            avg_daily = round2(exact_daily)
            velocity_target = math.ceil(exact_daily * cover_dec)
            days_of_cover = round2(Decimal(sellable_qty) / exact_daily)
        else:
            avg_daily = Decimal("0.00")
            velocity_target = 0
            days_of_cover = None

        target_stock = max(velocity_target, product.min_stock_level)
        suggested_qty = max(target_stock - sellable_qty, 0)
        if suggested_qty <= 0:
            continue

        if sellable_qty == 0:
            urgency = "CRITICAL"
            reason = "Out of stock"
        elif product.min_stock_level > 0 and sellable_qty < product.min_stock_level:
            urgency = "HIGH"
            reason = f"Below min level ({product.min_stock_level})"
        elif days_of_cover is not None and days_of_cover <= cover_dec / Decimal("3"):
            urgency = "HIGH"
            reason = f"{days_of_cover}d cover (< {cover_days}d target)"
        else:
            urgency = "MEDIUM"
            reason = (
                f"{days_of_cover}d cover (< {cover_days}d target)"
                if days_of_cover is not None
                else f"Below target ({target_stock})"
            )

        suggestions.append(
            ReorderSuggestion(
                product=product,
                sellable_qty=sellable_qty,
                net_sold_qty=net_sold_qty,
                avg_daily_sales=avg_daily,
                days_of_cover=days_of_cover,
                target_stock=target_stock,
                suggested_qty=suggested_qty,
                urgency=urgency,
                reason=reason,
            )
        )

    suggestions.sort(
        key=lambda row: (
            _URGENCY_ORDER[row.urgency],
            row.days_of_cover if row.days_of_cover is not None else Decimal("999999"),
            -row.suggested_qty,
            row.product.name.lower(),
        )
    )
    return suggestions
