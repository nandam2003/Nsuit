"""
Profit & Loss helpers used by both the dashboard widget and the full P&L report.

Revenue  = finalised sales taxable_amount  - sales return taxable credits
COGS     = finalised purchase taxable_amount - purchase return taxable credits
Gross Profit = Revenue - COGS

All figures are tax-exclusive (taxable_amount already has discounts removed).
Freight and adjustments are excluded from COGS so the number reflects
goods cost only; that keeps it comparable to revenue.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from nsuite_core.utils.money import round2

from nmed.billing.models import SalesInvoice, SalesReturn, SalesReturnItem
from nmed.purchasing.models import PurchaseInvoice, PurchaseReturn, PurchaseReturnItem


def _zero() -> Decimal:
    return Decimal("0")


@dataclass
class PnLMonth:
    year: int
    month: int
    revenue: Decimal       # sales taxable - return credits
    cogs: Decimal          # purchase taxable - return credits
    gross_profit: Decimal  # revenue - cogs
    sales_net: Decimal     # net_amount of sales invoices (for reference)
    purchase_net: Decimal  # net_amount of purchase invoices (for reference)

    @property
    def label(self) -> str:
        return f"{calendar.month_abbr[self.month]} {self.year}"

    @property
    def profit_pct(self) -> Decimal:
        if self.revenue == 0:
            return _zero()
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
        return_invoice__status=SalesReturn.Status.FINAL,
        return_invoice__credit_note_date__range=(start, end),
    ).aggregate(taxable=Sum("taxable_value"))
    return_credits = return_credits_agg["taxable"] or _zero()

    revenue = round2(sales_taxable - return_credits)

    # Purchase COGS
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
    )


def monthly_pnl(tenant_id, months: int = 12) -> list[PnLMonth]:
    """Return P&L data for the last `months` calendar months (oldest first)."""
    today = date.today()
    result: list[PnLMonth] = []
    for i in range(months - 1, -1, -1):
        # Walk backwards from current month
        month_num = today.month - i
        year = today.year
        while month_num <= 0:
            month_num += 12
            year -= 1
        days_in = calendar.monthrange(year, month_num)[1]
        m = pnl_for_range(tenant_id, date(year, month_num, 1), date(year, month_num, days_in))
        result.append(m)
    return result
