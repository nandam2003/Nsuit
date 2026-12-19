"""
Profit & Loss helpers used by both the dashboard widget and the full P&L report.

Revenue  = finalised sales taxable_amount  - sales return taxable credits
Purchases = finalised purchase taxable_amount - purchase return taxable credits
Difference = Revenue - Purchases

All figures are tax-exclusive (taxable_amount already has discounts removed).
This is not gross profit: purchases are not the cost of goods sold, and
inventory changes and operating expenses are not included.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from nsuite_core.utils.money import round2

from nmed.billing.models import SalesInvoice, SalesReturn, SalesReturnItem
from nmed.ledger.models import PaymentVoucher
from nmed.purchasing.models import PurchaseInvoice, PurchaseReturn, PurchaseReturnItem


def _zero() -> Decimal:
    return Decimal("0")


@dataclass
class PnLMonth:
    year: int
    month: int
    revenue: Decimal       # sales taxable - return credits
    cogs: Decimal          # legacy name: purchases less debit notes, not COGS
    gross_profit: Decimal  # legacy name: revenue less purchases, not gross profit
    sales_net: Decimal     # net_amount of sales invoices (for reference)
    purchase_net: Decimal  # net_amount of purchase invoices (for reference)
    sales_taxable: Decimal = Decimal("0")
    sales_returns: Decimal = Decimal("0")
    purchase_taxable: Decimal = Decimal("0")
    purchase_returns: Decimal = Decimal("0")

    @property
    def label(self) -> str:
        return f"{calendar.month_abbr[self.month]} {self.year}"

    @property
    def profit_pct(self) -> Decimal | None:
        if self.revenue <= 0:
            return None
        return (self.gross_profit / self.revenue * 100).quantize(Decimal("0.01"))


def pnl_for_range(tenant_id, start: date, end: date) -> PnLMonth:
    """Return a single PnLMonth for the given date range."""
    # Sales revenue
    sales_agg = SalesInvoice.objects.filter(
        tenant_id=tenant_id,
        status=SalesInvoice.Status.FINAL,
        bill_date__range=(start, end),
    ).aggregate(taxable=Sum("taxable_amount"), net=Sum("net_amount"))
    sales_taxable = sales_agg["taxable"] or _zero()
    sales_net = sales_agg["net"] or _zero()

    # Sales return credits (use line-level taxable_value so we match what was billed)
    return_credits_agg = SalesReturnItem.objects.filter(
        tenant_id=tenant_id,
        return_invoice__tenant_id=tenant_id,
        return_invoice__status=SalesReturn.Status.FINAL,
        return_invoice__credit_note_date__range=(start, end),
    ).aggregate(taxable=Sum("taxable_value"))
    return_credits = return_credits_agg["taxable"] or _zero()

    revenue = round2(sales_taxable - return_credits)

    # Purchases are not necessarily the cost of the goods sold in this period.
    purchase_agg = PurchaseInvoice.objects.filter(
        tenant_id=tenant_id,
        status=PurchaseInvoice.Status.FINAL,
        bill_date__range=(start, end),
    ).aggregate(taxable=Sum("taxable_amount"), net=Sum("net_amount"))
    purchase_taxable = purchase_agg["taxable"] or _zero()
    purchase_net = round2(purchase_agg["net"] or _zero())

    # Purchase return deductions
    pur_return_agg = PurchaseReturnItem.objects.filter(
        tenant_id=tenant_id,
        return_invoice__tenant_id=tenant_id,
        return_invoice__status=PurchaseReturn.Status.FINAL,
        return_invoice__debit_note_date__range=(start, end),
    ).aggregate(taxable=Sum("taxable_value"))
    pur_return_credits = pur_return_agg["taxable"] or _zero()

    cogs = round2(purchase_taxable - pur_return_credits)

    return PnLMonth(
        year=start.year,
        month=start.month,
        revenue=revenue,
        cogs=cogs,
        gross_profit=round2(revenue - cogs),
        sales_net=round2(sales_net),
        purchase_net=purchase_net,
        sales_taxable=round2(sales_taxable),
        sales_returns=round2(return_credits),
        purchase_taxable=round2(purchase_taxable),
        purchase_returns=round2(pur_return_credits),
    )


def pnl_by_month(tenant_id, start: date, end: date) -> list[PnLMonth]:
    """Split an inclusive date range into clipped calendar months."""
    result = []
    current = start
    while current <= end:
        last_day = calendar.monthrange(current.year, current.month)[1]
        month_end = min(end, date(current.year, current.month, last_day))
        result.append(pnl_for_range(tenant_id, current, month_end))
        if month_end == end:
            break
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return result


def monthly_pnl(tenant_id, months: int = 12) -> list[PnLMonth]:
    """Return P&L data for the last `months` calendar months (oldest first)."""
    today = timezone.localdate()
    month_index = today.year * 12 + today.month - 1 - (months - 1)
    start = date(month_index // 12, month_index % 12 + 1, 1)
    return pnl_by_month(tenant_id, start, today)


@dataclass
class ExpenseSummary:
    """Working purchase spend and cash outflow summary for a date range.

    Operating expenses (rent, salaries, utilities, etc.) are not yet modeled
    separately in NMed. `total_expenses` reflects finalised purchase bills less
    finalised purchase debit notes (inclusive of GST, freight and adjustments).
    `cash_outflow` is shown separately so payments are never double-counted
    against billed purchases.
    """

    net_purchases_taxable: Decimal
    net_input_gst: Decimal
    freight_and_adjustments: Decimal
    total_expenses: Decimal
    supplier_payments: Decimal
    customer_refunds: Decimal
    cash_outflow: Decimal
    purchase_bill_count: int = 0
    return_note_count: int = 0


def expenses_for_range(tenant_id, start: date, end: date) -> ExpenseSummary:
    """Return purchase-based expense and cash-outflow totals for [start, end]."""
    purchase_agg = PurchaseInvoice.objects.filter(
        tenant_id=tenant_id,
        status=PurchaseInvoice.Status.FINAL,
        bill_date__range=(start, end),
    ).aggregate(
        taxable=Sum("taxable_amount"),
        cgst=Sum("cgst_amount"),
        sgst=Sum("sgst_amount"),
        igst=Sum("igst_amount"),
        freight=Sum("freight_amount"),
        adjustment=Sum("adjustment_amount"),
        net=Sum("net_amount"),
    )
    purchase_bill_count = PurchaseInvoice.objects.filter(
        tenant_id=tenant_id,
        status=PurchaseInvoice.Status.FINAL,
        bill_date__range=(start, end),
    ).count()

    purchase_taxable = purchase_agg["taxable"] or _zero()
    purchase_gst = (
        (purchase_agg["cgst"] or _zero())
        + (purchase_agg["sgst"] or _zero())
        + (purchase_agg["igst"] or _zero())
    )
    freight_and_adj = round2(
        (purchase_agg["freight"] or _zero()) + (purchase_agg["adjustment"] or _zero())
    )
    purchase_net = purchase_agg["net"] or _zero()

    ret_qs = PurchaseReturn.objects.filter(
        tenant_id=tenant_id,
        status=PurchaseReturn.Status.FINAL,
        debit_note_date__range=(start, end),
    )
    return_note_count = ret_qs.count()
    ret_net = ret_qs.aggregate(net=Sum("net_amount"))["net"] or _zero()

    ret_item_agg = PurchaseReturnItem.objects.filter(
        tenant_id=tenant_id,
        return_invoice__tenant_id=tenant_id,
        return_invoice__status=PurchaseReturn.Status.FINAL,
        return_invoice__debit_note_date__range=(start, end),
    ).aggregate(
        taxable=Sum("taxable_value"),
        cgst=Sum("cgst_amount"),
        sgst=Sum("sgst_amount"),
        igst=Sum("igst_amount"),
    )
    ret_taxable = ret_item_agg["taxable"] or _zero()
    ret_gst = (
        (ret_item_agg["cgst"] or _zero())
        + (ret_item_agg["sgst"] or _zero())
        + (ret_item_agg["igst"] or _zero())
    )

    supplier_payments = PaymentVoucher.objects.filter(
        tenant_id=tenant_id,
        voucher_type=PaymentVoucher.VoucherType.PAYMENT,
        voucher_date__range=(start, end),
    ).aggregate(total=Sum("amount"))["total"] or _zero()

    customer_refunds = PaymentVoucher.objects.filter(
        tenant_id=tenant_id,
        voucher_type=PaymentVoucher.VoucherType.REFUND,
        voucher_date__range=(start, end),
    ).aggregate(total=Sum("amount"))["total"] or _zero()

    return ExpenseSummary(
        net_purchases_taxable=round2(purchase_taxable - ret_taxable),
        net_input_gst=round2(purchase_gst - ret_gst),
        freight_and_adjustments=freight_and_adj,
        total_expenses=round2(purchase_net - ret_net),
        supplier_payments=round2(supplier_payments),
        customer_refunds=round2(customer_refunds),
        cash_outflow=round2(supplier_payments + customer_refunds),
        purchase_bill_count=purchase_bill_count,
        return_note_count=return_note_count,
    )
