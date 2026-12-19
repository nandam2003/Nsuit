"""Derived payment-status helpers for finalized SalesInvoice rows.

Finalized SalesInvoice rows are guarded as immutable at the database level, so
paid/returned/outstanding figures and status labels are computed directly from
PaymentAllocation and finalized SalesReturn records.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from nsuite_core.context import get_current_tenant_id

from nmed.ledger.models import PaymentAllocation

from .models import SalesInvoice, SalesReturn

MONEY_FIELD = DecimalField(max_digits=14, decimal_places=2)
ZERO_MONEY = Decimal("0.00")


@dataclass(frozen=True)
class InvoicePaymentSummary:
    paid_amount: Decimal
    returned_amount: Decimal
    outstanding_amount: Decimal
    status: str
    status_label: str
    badge_class: str
    due_date: date | None
    days_overdue: int
    is_overdue: bool


def _compute_summary(
    *,
    invoice: SalesInvoice,
    allocated: Decimal,
    returned: Decimal,
    today: date,
    credit_period_days: int = 0,
) -> InvoicePaymentSummary:
    allocated = allocated or ZERO_MONEY
    returned = returned or ZERO_MONEY
    net_amount = invoice.net_amount or ZERO_MONEY

    if invoice.status == SalesInvoice.Status.DRAFT:
        return InvoicePaymentSummary(
            paid_amount=ZERO_MONEY,
            returned_amount=returned,
            outstanding_amount=ZERO_MONEY,
            status="DRAFT",
            status_label="Draft",
            badge_class="badge-gray",
            due_date=None,
            days_overdue=0,
            is_overdue=False,
        )
    if invoice.status == SalesInvoice.Status.CANCELLED:
        return InvoicePaymentSummary(
            paid_amount=ZERO_MONEY,
            returned_amount=returned,
            outstanding_amount=ZERO_MONEY,
            status="CANCELLED",
            status_label="Cancelled",
            badge_class="badge-gray",
            due_date=None,
            days_overdue=0,
            is_overdue=False,
        )

    if invoice.payment_mode != SalesInvoice.PaymentMode.CREDIT:
        return InvoicePaymentSummary(
            paid_amount=net_amount,
            returned_amount=returned,
            outstanding_amount=ZERO_MONEY,
            status="PAID",
            status_label="Paid",
            badge_class="badge-green",
            due_date=invoice.bill_date,
            days_overdue=0,
            is_overdue=False,
        )

    effective_due = max(net_amount - returned, ZERO_MONEY)
    outstanding = max(effective_due - allocated, ZERO_MONEY)
    due_date = invoice.bill_date + timedelta(days=max(credit_period_days or 0, 0))
    days_overdue = max((today - due_date).days, 0) if outstanding > ZERO_MONEY else 0
    is_overdue = outstanding > ZERO_MONEY and days_overdue > 0

    if outstanding <= ZERO_MONEY:
        if allocated <= ZERO_MONEY and returned > ZERO_MONEY:
            return InvoicePaymentSummary(
                paid_amount=ZERO_MONEY,
                returned_amount=returned,
                outstanding_amount=ZERO_MONEY,
                status="RETURNED",
                status_label="Returned",
                badge_class="badge-gray",
                due_date=due_date,
                days_overdue=0,
                is_overdue=False,
            )
        return InvoicePaymentSummary(
            paid_amount=allocated,
            returned_amount=returned,
            outstanding_amount=ZERO_MONEY,
            status="PAID",
            status_label="Paid",
            badge_class="badge-green",
            due_date=due_date,
            days_overdue=0,
            is_overdue=False,
        )
    if allocated > ZERO_MONEY:
        return InvoicePaymentSummary(
            paid_amount=allocated,
            returned_amount=returned,
            outstanding_amount=outstanding,
            status="PARTIAL",
            status_label="Partially Paid",
            badge_class="badge-yellow",
            due_date=due_date,
            days_overdue=days_overdue,
            is_overdue=is_overdue,
        )
    return InvoicePaymentSummary(
        paid_amount=ZERO_MONEY,
        returned_amount=returned,
        outstanding_amount=outstanding,
        status="DUE",
        status_label="Due",
        badge_class="badge-red",
        due_date=due_date,
        days_overdue=days_overdue,
        is_overdue=is_overdue,
    )


def annotate_sales_invoices(queryset, *, tenant_id=None):
    """Annotate a SalesInvoice queryset with allocated_total and returned_total.

    Uses correlated subqueries so multiple allocations and multiple returns on
    the same invoice never multiply each other.
    """
    tid = tenant_id or get_current_tenant_id()
    zero = Value(ZERO_MONEY, output_field=MONEY_FIELD)

    alloc_qs = PaymentAllocation.unscoped_objects.filter(
        invoice_id=OuterRef("pk"),
        tenant_id=tid,
        voucher__tenant_id=tid,
    ).values("invoice_id").annotate(total=Sum("amount")).values("total")

    ret_qs = SalesReturn.unscoped_objects.filter(
        original_invoice_id=OuterRef("pk"),
        tenant_id=tid,
        status=SalesReturn.Status.FINAL,
    ).values("original_invoice_id").annotate(total=Sum("net_amount")).values("total")

    return queryset.annotate(
        allocated_total=Coalesce(Subquery(alloc_qs, output_field=MONEY_FIELD), zero),
        returned_total=Coalesce(Subquery(ret_qs, output_field=MONEY_FIELD), zero),
    )


def attach_payment_summary(invoice: SalesInvoice, *, today: date | None = None) -> InvoicePaymentSummary:
    """Attach `.payment` (InvoicePaymentSummary) to an invoice instance."""
    today = today or timezone.localdate()
    if hasattr(invoice, "allocated_total") and hasattr(invoice, "returned_total"):
        allocated = invoice.allocated_total
        returned = invoice.returned_total
    else:
        allocated = PaymentAllocation.objects.filter(invoice=invoice).aggregate(
            total=Sum("amount")
        )["total"] or ZERO_MONEY
        returned = SalesReturn.objects.filter(
            original_invoice=invoice, status=SalesReturn.Status.FINAL
        ).aggregate(total=Sum("net_amount"))["total"] or ZERO_MONEY
    credit_days = invoice.customer.credit_period_days if invoice.customer_id else 0
    summary = _compute_summary(
        invoice=invoice,
        allocated=allocated,
        returned=returned,
        today=today,
        credit_period_days=credit_days,
    )
    invoice.payment = summary
    return summary


def customer_pending_map(*, tenant_id, customer_ids) -> dict:
    """Return {customer_id: {'invoice_count': int, 'pending_count': int, 'pending_total': Decimal}}."""
    if not customer_ids:
        return {}
    today = timezone.localdate()
    invoices = (
        annotate_sales_invoices(
            SalesInvoice.unscoped_objects.filter(
                tenant_id=tenant_id,
                customer_id__in=customer_ids,
                status=SalesInvoice.Status.FINAL,
            ).select_related("customer"),
            tenant_id=tenant_id,
        )
    )
    stats: dict = {}
    for inv in invoices:
        summary = _compute_summary(
            invoice=inv,
            allocated=inv.allocated_total,
            returned=inv.returned_total,
            today=today,
            credit_period_days=inv.customer.credit_period_days,
        )
        entry = stats.setdefault(
            inv.customer_id,
            {"invoice_count": 0, "pending_count": 0, "pending_total": ZERO_MONEY, "overdue_count": 0},
        )
        entry["invoice_count"] += 1
        if summary.outstanding_amount > ZERO_MONEY:
            entry["pending_count"] += 1
            entry["pending_total"] += summary.outstanding_amount
            if summary.is_overdue:
                entry["overdue_count"] += 1
    return stats
