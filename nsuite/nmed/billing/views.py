from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DetailView, ListView
from nsuite_core.permissions import BillingRequiredMixin, TenantRequiredMixin
from nsuite_core.utils.text import amount_in_words

from .forms import (
    SalesEntryForm,
    SalesLineFormSet,
    SalesReturnForm,
    SalesReturnLineFormSet,
    customer_current_balance,
)
from .models import SalesInvoice, SalesReturn
from .pdf_service import PdfResponseMixin
from .return_service import ReturnLine, post_sales_return
from .services import SalesLine, calculate_invoice_amounts, post_sale
from .tax_service import calculate_sales_line


class SalesListView(TenantRequiredMixin, ListView):
    model = SalesInvoice
    template_name = "nmed/billing/list.html"
    context_object_name = "invoices"

    def get_queryset(self):
        return super().get_queryset().order_by("-bill_date", "-created_at")


class SalesDetailView(TenantRequiredMixin, DetailView):
    model = SalesInvoice
    template_name = "nmed/billing/detail.html"
    context_object_name = "invoice"

    def get_context_data(self, **kwargs):
        return super().get_context_data(amount_words=amount_in_words(self.object.net_amount), **kwargs)


class SalesPrintView(TenantRequiredMixin, DetailView):
    model = SalesInvoice
    template_name = "nmed/billing/print.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return super().get_queryset().filter(status=SalesInvoice.Status.FINAL)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["amount_words"] = amount_in_words(self.object.net_amount)
        context["tax_summary"] = self.object.items.values("gst_rate").annotate(
            taxable=Sum("taxable_value"), cgst=Sum("cgst_amount"),
            sgst=Sum("sgst_amount"), igst=Sum("igst_amount"),
        ).order_by("gst_rate")
        return context


class SalesPdfView(PdfResponseMixin, SalesPrintView):
    pass


class SalesCreateView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/billing/form.html"

    def get(self, request):
        return render(request, self.template_name, {
            "form": SalesEntryForm(initial={"invoice_type": request.user.tenant.default_invoice_type}),
            "formset": SalesLineFormSet(prefix="lines"),
        })

    def post(self, request):
        form = SalesEntryForm(request.POST)
        formset = SalesLineFormSet(request.POST, prefix="lines")
        if form.is_valid() and formset.is_valid():
            lines = [
                SalesLine(
                    product_id=data["product"].pk,
                    batch_id=data["batch"].pk if data.get("batch") else None,
                    quantity=data["quantity"],
                    free_quantity=data["free_quantity"],
                    rate=data["rate"],
                    discount_pct=data["discount_pct"],
                )
                for data in formset.cleaned_data if data
            ]
            try:
                invoice = post_sale(
                    submission_key=form.cleaned_data["submission_key"],
                    customer_id=form.cleaned_data["customer"].pk,
                    bill_date=form.cleaned_data["bill_date"],
                    invoice_type=form.cleaned_data["invoice_type"],
                    payment_mode=form.cleaned_data["payment_mode"], lines=lines,
                    bill_discount_pct=form.cleaned_data["bill_discount_pct"],
                    freight=form.cleaned_data["freight"], adjustment=form.cleaned_data["adjustment"],
                    message=form.cleaned_data["message"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("sales_detail", pk=invoice.pk)
        return render(request, self.template_name, {"form": form, "formset": formset})


class SalesPreviewView(BillingRequiredMixin, TenantRequiredMixin, View):
    def post(self, request):
        form = SalesEntryForm(request.POST)
        formset = SalesLineFormSet(request.POST, prefix="lines")
        if not form.is_valid() or not formset.is_valid():
            return JsonResponse({"detail": "Complete valid customer, invoice and item fields to preview."}, status=400)
        tenant = request.user.tenant
        customer = form.cleaned_data["customer"]
        amounts = []
        quantities = {}
        try:
            for data in formset.cleaned_data:
                if not data:
                    continue
                product = data["product"]
                batch = data.get("batch")
                if product.manufacturer.tenant_id != tenant.pk or (
                    product.hsn_id and product.hsn.tenant_id != tenant.pk
                ):
                    raise ValueError("A product has a cross-agency manufacturer or HSN.")
                total_units = data["quantity"] + data["free_quantity"]
                if not product.is_composite:
                    if not batch:
                        raise ValueError(f"Select a batch for {product.name}.")
                    quantities[batch.pk] = quantities.get(batch.pk, 0) + total_units
                    if quantities[batch.pk] > batch.current_qty:
                        raise ValueError(f"Insufficient stock for batch {batch.batch_number}.")
                else:
                    comps = list(product.components.select_related("component").all())
                    if len(comps) == 1:
                        comp = comps[0]
                        if not batch:
                            raise ValueError(f"Select a batch of {comp.component.name} for {product.name}.")
                        needed = total_units * comp.quantity
                        quantities[batch.pk] = quantities.get(batch.pk, 0) + needed
                        if quantities[batch.pk] > batch.current_qty:
                            raise ValueError(f"Insufficient stock for batch {batch.batch_number}.")
                amounts.append(calculate_sales_line(
                    qty=data["quantity"], rate=data["rate"], discount_pct=data["discount_pct"],
                    gst_rate=product.gst_rate, invoice_type=form.cleaned_data["invoice_type"],
                    seller_state=tenant.state_code, buyer_state=customer.state_code, buyer_gstin=customer.gstin,
                ))
            totals = calculate_invoice_amounts(
                lines=amounts, bill_discount_pct=form.cleaned_data["bill_discount_pct"],
                freight=form.cleaned_data["freight"], adjustment=form.cleaned_data["adjustment"],
                invoice_type=form.cleaned_data["invoice_type"], seller_state=tenant.state_code,
                buyer_state=customer.state_code, buyer_gstin=customer.gstin,
            )
        except ValueError as exc:
            return JsonResponse({"detail": str(exc)}, status=400)
        balance = customer_current_balance(customer)
        projected = balance + totals.net if form.cleaned_data["payment_mode"] == SalesInvoice.PaymentMode.CREDIT else balance
        limit_exceeded = customer.credit_limit > 0 and projected > customer.credit_limit
        return JsonResponse({
            "gross": f"{totals.gross:.2f}", "discount": f"{totals.line_discount + totals.bill_discount:.2f}",
            "taxable": f"{totals.taxable:.2f}", "cgst": f"{totals.cgst:.2f}", "sgst": f"{totals.sgst:.2f}",
            "igst": f"{totals.igst:.2f}", "round_off": f"{totals.round_off:.2f}", "net": f"{totals.net:.2f}",
            "current_balance": f"{balance:.2f}", "projected_balance": f"{projected:.2f}",
            "credit_limit": f"{customer.credit_limit:.2f}", "credit_limit_exceeded": limit_exceeded,
        })


class SalesReturnListView(TenantRequiredMixin, ListView):
    model = SalesReturn
    template_name = "nmed/billing/returns.html"
    context_object_name = "returns"

    def get_queryset(self):
        return super().get_queryset().select_related("original_invoice").order_by("-credit_note_date", "-created_at")


class SalesReturnDetailView(TenantRequiredMixin, DetailView):
    model = SalesReturn
    template_name = "nmed/billing/return_detail.html"
    context_object_name = "credit_note"

    def get_queryset(self):
        return super().get_queryset().select_related("original_invoice")


class SalesReturnPrintView(SalesReturnDetailView):
    template_name = "nmed/billing/return_print.html"

    def get_queryset(self):
        return super().get_queryset().filter(status=SalesReturn.Status.FINAL)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        note = self.object
        context.update(
            document_type="Credit Note",
            number=note.credit_note_number,
            document_date=note.credit_note_date,
            reference=note.original_invoice.bill_number,
            agency=note.agency_snapshot,
            party=note.customer_snapshot,
            amount_words=amount_in_words(note.net_amount),
            lines=[
                {
                    "product": item.product_name, "batch": item.batch_number, "expiry": item.expiry_date,
                    "quantity": item.qty_returned, "free": item.free_qty_returned, "unit": item.billing_unit_label,
                    "taxable": item.taxable_value, "gst": item.gst_rate, "cgst": item.cgst_amount,
                    "sgst": item.sgst_amount, "igst": item.igst_amount, "total": item.line_total,
                }
                for item in note.items.all()
            ],
            taxable=note.taxable_amount, cgst=note.cgst_amount, sgst=note.sgst_amount,
            igst=note.igst_amount, total=note.net_amount,
        )
        return context


class SalesReturnPdfView(PdfResponseMixin, SalesReturnPrintView):
    pass


class SalesReturnCreateView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/billing/return_form.html"

    def get_invoice(self):
        return get_object_or_404(
            SalesInvoice.objects.filter(status=SalesInvoice.Status.FINAL), pk=self.kwargs["invoice_pk"]
        )

    def get(self, request, invoice_pk):
        invoice = self.get_invoice()
        return render(request, self.template_name, {
            "invoice": invoice, "form": SalesReturnForm(),
            "formset": SalesReturnLineFormSet(prefix="lines", form_kwargs={"invoice": invoice}),
        })

    def post(self, request, invoice_pk):
        invoice = self.get_invoice()
        form = SalesReturnForm(request.POST)
        formset = SalesReturnLineFormSet(request.POST, prefix="lines", form_kwargs={"invoice": invoice})
        if form.is_valid() and formset.is_valid():
            lines = [
                ReturnLine(
                    original_item_id=data["item"].pk, quantity=data["quantity"],
                    free_quantity=data["free_quantity"], quarantine=data["quarantine"],
                )
                for data in formset.cleaned_data if data
            ]
            try:
                credit_note = post_sales_return(
                    submission_key=form.cleaned_data["submission_key"], invoice_id=invoice.pk,
                    return_date=form.cleaned_data["return_date"], reason=form.cleaned_data["reason"],
                    lines=lines,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("sales_return_detail", pk=credit_note.pk)
        return render(request, self.template_name, {"invoice": invoice, "form": form, "formset": formset})
