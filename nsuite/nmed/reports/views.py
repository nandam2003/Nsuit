import calendar
import csv
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.core.exceptions import SuspiciousOperation
from django.db.models import Sum
from django.http import HttpResponse, QueryDict
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView
from nsuite_core.permissions import AccountantRequiredMixin, TenantRequiredMixin
from nsuite_core.utils.money import round2

from nmed.billing.models import SalesInvoice, SalesItem, SalesReturn, SalesReturnItem
from nmed.inventory.models import Batch, QuarantinedStock
from nmed.purchasing.models import PurchaseInvoice, PurchaseReturn, PurchaseReturnItem


@dataclass
class GstSummaryRow:
    invoice: SalesInvoice | None
    snapshot: dict[str, str]
    rate: Decimal
    taxable: Decimal = Decimal("0")
    cgst: Decimal = Decimal("0")
    sgst: Decimal = Decimal("0")
    igst: Decimal = Decimal("0")


def _csv_text(value):
    text = str(value or "")
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _month_range(request):
    value = request.GET.get("month", "")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        raise SuspiciousOperation("A month in YYYY-MM format is required.")
    year, month = map(int, value.split("-"))
    try:
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    except (ValueError, OverflowError) as exc:
        raise SuspiciousOperation("Invalid report month.") from exc


def _response(filename):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("\ufeff")
    return response


class ReportIndexView(AccountantRequiredMixin, TenantRequiredMixin, TemplateView):
    template_name = "nmed/reports/index.html"


class StockValuationView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        batches = list(
            Batch.objects.select_related("product").filter(current_qty__gt=0)
            .order_by("product__name", "expiry_date", "batch_number")
        )
        held = list(
            QuarantinedStock.objects.filter(released_at__isnull=True)
            .select_related("batch", "batch__product").order_by("batch__product__name", "batch__expiry_date")
        )
        for batch in batches:
            if batch.product.tenant_id != request.user.tenant_id:
                raise SuspiciousOperation("Invalid product on a batch.")
        for stock in held:
            if (
                stock.batch.tenant_id != request.user.tenant_id
                or stock.batch.product.tenant_id != request.user.tenant_id
            ):
                raise SuspiciousOperation("Invalid batch on quarantined stock.")
        response = _response("stock-valuation.csv")
        writer = csv.writer(response)
        writer.writerow([
            "Product", "Batch", "Expiry", "Quantity", "Purchase rate",
            "Cost value", "MRP", "MRP value", "Quarantined",
        ])
        for batch in batches:
            cost = round2(batch.purchase_rate * batch.current_qty)
            mrp_value = round2(batch.mrp * batch.current_qty)
            writer.writerow([
                _csv_text(batch.product.name), _csv_text(batch.batch_number), batch.expiry_date.isoformat(),
                batch.current_qty, batch.purchase_rate, cost, batch.mrp, mrp_value,
                "Yes" if batch.quarantine else "No",
            ])
        for stock in held:
            batch = stock.batch
            writer.writerow([
                _csv_text(batch.product.name), _csv_text(batch.batch_number), batch.expiry_date.isoformat(),
                stock.quantity, batch.purchase_rate, round2(batch.purchase_rate * stock.quantity), batch.mrp,
                round2(batch.mrp * stock.quantity), "Return holding",
            ])
        return response


class SalesRegisterView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        start, end = _month_range(request)
        invoices = SalesInvoice.objects.filter(
            status=SalesInvoice.Status.FINAL, bill_date__range=(start, end)
        ).order_by("bill_date", "bill_number")
        response = _response(f"sales-register-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow([
            "Bill number", "Date", "Type", "Customer", "GSTIN", "State code", "Gross",
            "Discount", "Taxable", "CGST", "SGST", "IGST", "Freight", "Adjustment", "Round off", "Net",
        ])
        for invoice in invoices:
            customer = invoice.customer_snapshot
            writer.writerow([
                _csv_text(invoice.bill_number), invoice.bill_date.isoformat(), invoice.invoice_type,
                _csv_text(customer.get("name", "")), _csv_text(customer.get("gstin", "")),
                _csv_text(customer.get("state_code", "")), invoice.gross_amount, invoice.total_discount,
                invoice.taxable_amount, invoice.cgst_amount, invoice.sgst_amount, invoice.igst_amount,
                invoice.freight_amount, invoice.adjustment_amount, invoice.round_off, invoice.net_amount,
            ])
        return response


class HsnSummaryView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        start, end = _month_range(request)
        items = SalesItem.objects.filter(
            invoice__tenant_id=request.user.tenant_id,
            invoice__status=SalesInvoice.Status.FINAL,
            invoice__bill_date__range=(start, end),
        ).values("hsn_code", "gst_rate", "unit_label").annotate(
            quantity=Sum("qty"), free_quantity=Sum("free_qty"), taxable=Sum("taxable_value"),
            cgst=Sum("cgst_amount"), sgst=Sum("sgst_amount"), igst=Sum("igst_amount"),
        ).order_by("hsn_code", "gst_rate", "unit_label")
        response = _response(f"sales-hsn-summary-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow(["HSN", "GST rate", "Unit", "Quantity", "Free quantity", "Taxable", "CGST", "SGST", "IGST"])
        for item in items:
            writer.writerow([
                _csv_text(item["hsn_code"]), item["gst_rate"], item["unit_label"] or "Unit",
                item["quantity"], item["free_quantity"], item["taxable"],
                item["cgst"], item["sgst"], item["igst"],
            ])
        return response


class PurchaseRegisterView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        start, end = _month_range(request)
        invoices = PurchaseInvoice.objects.filter(
            status=PurchaseInvoice.Status.FINAL, bill_date__range=(start, end)
        ).select_related("supplier").order_by("bill_date", "bill_number")
        response = _response(f"purchase-register-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow([
            "Bill number", "Date", "Supplier invoice", "Supplier invoice date", "Supplier", "GSTIN", "Identity source",
            "Type", "Rate convention", "Gross", "Discount", "Taxable", "CGST", "SGST", "IGST",
            "Freight", "Adjustment", "Round off", "Net",
        ])
        for invoice in invoices:
            if invoice.supplier.tenant_id != request.user.tenant_id:
                raise SuspiciousOperation("A purchase has a cross-agency supplier.")
            supplier = invoice.supplier_snapshot
            source = "Snapshot"
            if not supplier:
                supplier = {"name": invoice.supplier.name, "gstin": invoice.supplier.gstin}
                source = "Current master; historical snapshot unavailable"
            writer.writerow([
                _csv_text(invoice.bill_number), invoice.bill_date.isoformat(),
                _csv_text(invoice.supplier_invoice_no),
                invoice.supplier_invoice_date.isoformat() if invoice.supplier_invoice_date else "",
                _csv_text(supplier.get("name", "")), _csv_text(supplier.get("gstin", "")), source, invoice.invoice_type,
                "Inclusive" if invoice.purchase_rate_inclusive else "Exclusive", invoice.gross_amount,
                invoice.total_discount, invoice.taxable_amount, invoice.cgst_amount, invoice.sgst_amount,
                invoice.igst_amount, invoice.freight_amount, invoice.adjustment_amount, invoice.round_off,
                invoice.net_amount,
            ])
        return response


class SalesGstSummaryView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request, category):
        if category not in ("b2b", "b2c"):
            raise SuspiciousOperation("Unknown sales summary category.")
        start, end = _month_range(request)
        items = SalesItem.objects.filter(
            invoice__tenant_id=request.user.tenant_id, invoice__status=SalesInvoice.Status.FINAL,
            invoice__invoice_type=SalesInvoice.InvoiceType.TAX_INVOICE,
            invoice__bill_date__range=(start, end),
        ).select_related("invoice").order_by("invoice__bill_date", "invoice__bill_number", "gst_rate")
        grouped = {}
        for item in items:
            snapshot = item.invoice.customer_snapshot
            registered = bool(snapshot.get("gstin"))
            if registered != (category == "b2b"):
                continue
            if registered:
                key = (item.invoice_id, item.gst_rate)
            else:
                key = (snapshot.get("state_code", ""), item.gst_rate)
            if key not in grouped:
                grouped[key] = GstSummaryRow(item.invoice if registered else None, snapshot, item.gst_rate)
            row = grouped[key]
            row.taxable += item.taxable_value
            row.cgst += item.cgst_amount
            row.sgst += item.sgst_amount
            row.igst += item.igst_amount
        response = _response(f"sales-{category}-summary-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow(["Bill number", "Date", "Customer", "GSTIN", "State code", "GST rate", "Taxable", "CGST", "SGST", "IGST"])
        for row in grouped.values():
            invoice = row.invoice
            snapshot = row.snapshot
            writer.writerow([
                _csv_text(invoice.bill_number) if invoice else "", invoice.bill_date.isoformat() if invoice else "",
                _csv_text(snapshot.get("name", "")) if invoice else "",
                _csv_text(snapshot.get("gstin", "")) if invoice else "",
                _csv_text(snapshot.get("state_code", "")), row.rate, row.taxable, row.cgst, row.sgst, row.igst,
            ])
        return response


class CreditNoteRegisterView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        start, end = _month_range(request)
        items = SalesReturnItem.objects.filter(
            return_invoice__tenant_id=request.user.tenant_id,
            return_invoice__status=SalesReturn.Status.FINAL,
            return_invoice__credit_note_date__range=(start, end),
            return_invoice__original_invoice__tenant_id=request.user.tenant_id,
            original_item__tenant_id=request.user.tenant_id,
        ).select_related("return_invoice", "return_invoice__original_invoice", "original_item").order_by(
            "return_invoice__credit_note_date", "return_invoice__credit_note_number"
        )
        response = _response(f"sales-credit-notes-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow(["Credit note", "Date", "Original invoice", "Customer", "GSTIN", "Identity source", "HSN", "GST rate", "Taxable", "CGST", "SGST", "IGST", "Credit"])
        for item in items:
            note = item.return_invoice
            customer = note.customer_snapshot or note.original_invoice.customer_snapshot
            source = "Snapshot" if note.customer_snapshot else "Original invoice; note snapshot unavailable"
            writer.writerow([
                _csv_text(note.credit_note_number), note.credit_note_date.isoformat(),
                _csv_text(note.original_invoice.bill_number), _csv_text(customer.get("name", "")),
                _csv_text(customer.get("gstin", "")), source, _csv_text(item.original_item.hsn_code),
                item.gst_rate, item.taxable_value, item.cgst_amount, item.sgst_amount,
                item.igst_amount, item.line_total,
            ])
        return response



# ── Profit & Loss ──────────────────────────────────────────────────────────

def _pnl_range(params, default="12m"):
    from nsuite_core.utils.dates import financial_year_for, fy_start

    start_value = params.get("start", "")
    end_value = params.get("end", "")
    period = params.get("period", "custom" if "start" in params or "end" in params else default)
    today = timezone.localdate()
    if period in ("3m", "6m", "12m"):
        month_index = today.year * 12 + today.month - int(period[:-1])
        return period, date(month_index // 12, month_index % 12 + 1, 1), today
    fiscal_start = fy_start(financial_year_for(today))
    if period == "fy":
        return period, fiscal_start, today
    if period in ("q1", "q2", "q3", "q4"):
        month_index = fiscal_start.year * 12 + fiscal_start.month - 1 + (int(period[1]) - 1) * 3
        start = date(month_index // 12, month_index % 12 + 1, 1)
        end_index = month_index + 2
        year, month = end_index // 12, end_index % 12 + 1
        return period, start, date(year, month, calendar.monthrange(year, month)[1])
    if period != "custom":
        raise SuspiciousOperation("Unknown report period.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_value) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", end_value
    ):
        raise SuspiciousOperation("Both report dates must be in YYYY-MM-DD format.")
    try:
        start, end = date.fromisoformat(start_value), date.fromisoformat(end_value)
    except ValueError as exc:
        raise SuspiciousOperation("Invalid report date.") from exc
    if end < start:
        raise SuspiciousOperation("The report end date must not precede the start date.")
    if (end.year - start.year) * 12 + end.month - start.month >= 24:
        raise SuspiciousOperation("The report can cover at most 24 calendar months.")
    return period, start, end


class PnlReportView(AccountantRequiredMixin, TenantRequiredMixin, TemplateView):
    template_name = "nmed/reports/pnl.html"

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if any(key in request.GET for key in ("period", "start", "end")):
            response.set_signed_cookie(
                self._preference_cookie(), self.preference.urlencode(), max_age=365 * 24 * 60 * 60,
                httponly=True, secure=request.is_secure(), samesite="Lax",
            )
        return response

    def _preference_cookie(self):
        return f"pnl_period_{self.request.user.pk}_{self.request.user.tenant_id}"

    def get_context_data(self, **kwargs):
        from nmed.reports.pnl_service import pnl_by_month, pnl_for_range

        ctx = super().get_context_data(**kwargs)
        tenant_id = self.request.user.tenant_id
        params = self.request.GET
        if not any(key in params for key in ("period", "start", "end")):
            saved = self.request.get_signed_cookie(self._preference_cookie(), default="")
            params = QueryDict(saved)
        period, start, end = _pnl_range(params)
        self.preference = QueryDict(mutable=True)
        self.preference["period"] = period
        if period == "custom":
            self.preference.update({"start": start.isoformat(), "end": end.isoformat()})
        months = pnl_by_month(tenant_id, start, end)
        ctx["months"] = months
        ctx["summary"] = pnl_for_range(tenant_id, start, end)
        ctx["start"] = start
        ctx["end"] = end
        ctx["period"] = period
        ctx["chart_data"] = [
            {"label": row.label, "revenue": float(row.revenue), "purchases": float(row.cogs),
             "difference": float(row.gross_profit)}
            for row in months
        ]
        return ctx


class PnlJsonView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        from django.http import JsonResponse

        from nmed.reports.pnl_service import (
            expenses_for_range,
            monthly_pnl,
            pnl_by_month,
            pnl_for_range,
        )

        if "period" in request.GET:
            period, start, end = _pnl_range(request.GET)
            if period == "custom":
                raise SuspiciousOperation("Custom dates are not available on the dashboard.")
            rows = pnl_by_month(request.user.tenant_id, start, end)
        else:
            try:
                months_param = int(request.GET.get("months", 12))
            except (TypeError, ValueError):
                months_param = 12
            months_param = max(1, min(24, months_param))
            rows = monthly_pnl(request.user.tenant_id, months=months_param)
            start = date(rows[0].year, rows[0].month, 1)
            end = timezone.localdate()
        summary = pnl_for_range(request.user.tenant_id, start, end)
        expenses = expenses_for_range(request.user.tenant_id, start, end)
        return JsonResponse({
            "start": start.isoformat(),
            "end": end.isoformat(),
            "summary": {
                "revenue": float(summary.revenue),
                "purchases": float(summary.cogs),
                "difference": float(summary.gross_profit),
                "difference_pct": float(summary.profit_pct) if summary.profit_pct is not None else None,
            },
            "expenses": {
                "net_purchases_taxable": float(expenses.net_purchases_taxable),
                "net_input_gst": float(expenses.net_input_gst),
                "freight_and_adjustments": float(expenses.freight_and_adjustments),
                "round_off": float(expenses.round_off),
                "total_expenses": float(expenses.total_expenses),
                "supplier_payments": float(expenses.supplier_payments),
                "customer_refunds": float(expenses.customer_refunds),
                "cash_outflow": float(expenses.cash_outflow),
                "purchase_bill_count": expenses.purchase_bill_count,
                "return_note_count": expenses.return_note_count,
            },
            "data": [
                {
                    "label": r.label,
                    "revenue": float(r.revenue),
                    "cogs": float(r.cogs),
                    "profit": float(r.gross_profit),
                }
                for r in rows
            ]
        })


class PnlCsvView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        from nmed.reports.pnl_service import pnl_by_month

        _, start, end = _pnl_range(request.GET)
        rows = pnl_by_month(request.user.tenant_id, start, end)
        resp = _response(f"sales-purchases-{start.isoformat()}-{end.isoformat()}.csv")
        writer = csv.writer(resp)
        writer.writerow([
            "Period", "From", "To", "Net sales (taxable)", "Net purchases (taxable)", "Sales less purchases",
            "Difference / sales %", "Sales invoices (taxable)", "Sales returns (taxable)",
            "Purchase invoices (taxable)", "Purchase returns (taxable)",
        ])
        for r in rows:
            row_start = max(start, date(r.year, r.month, 1))
            row_end = min(end, date(r.year, r.month, calendar.monthrange(r.year, r.month)[1]))
            writer.writerow([
                _csv_text(r.label), row_start.isoformat(), row_end.isoformat(), r.revenue, r.cogs, r.gross_profit,
                r.profit_pct if r.profit_pct is not None else "", r.sales_taxable,
                r.sales_returns, r.purchase_taxable, r.purchase_returns,
            ])
        return resp

class DebitNoteRegisterView(AccountantRequiredMixin, TenantRequiredMixin, View):
    def get(self, request):
        start, end = _month_range(request)
        items = PurchaseReturnItem.objects.filter(
            return_invoice__tenant_id=request.user.tenant_id,
            return_invoice__status=PurchaseReturn.Status.FINAL,
            return_invoice__debit_note_date__range=(start, end),
            return_invoice__supplier__tenant_id=request.user.tenant_id,
        ).select_related("return_invoice", "return_invoice__original_invoice", "return_invoice__supplier", "original_item").order_by(
            "return_invoice__debit_note_date", "return_invoice__debit_note_number"
        )
        response = _response(f"purchase-debit-notes-{start:%Y-%m}.csv")
        writer = csv.writer(response)
        writer.writerow(["Debit note", "Date", "Original purchase", "Supplier", "GSTIN", "Identity source", "HSN", "GST rate", "Taxable", "CGST", "SGST", "IGST", "Debit"])
        for item in items:
            note = item.return_invoice
            if item.original_item_id and item.original_item.tenant_id != request.user.tenant_id:
                raise SuspiciousOperation("A debit note item references another agency.")
            supplier = note.supplier_snapshot
            source = "Snapshot"
            if not supplier:
                supplier = {"name": note.supplier.name, "gstin": note.supplier.gstin}
                source = "Current master; historical snapshot unavailable"
            writer.writerow([
                _csv_text(note.debit_note_number), note.debit_note_date.isoformat(),
                _csv_text(note.original_invoice.bill_number if note.original_invoice_id else ""),
                _csv_text(supplier.get("name", "")), _csv_text(supplier.get("gstin", "")), source,
                _csv_text(item.original_item.hsn_code if item.original_item_id else ""),
                item.gst_rate, item.taxable_value, item.cgst_amount, item.sgst_amount,
                item.igst_amount, item.line_total,
            ])
        return response

