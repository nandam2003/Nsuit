from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import DetailView, ListView
from nsuite_core.permissions import (
    AccountantRequiredMixin,
    BillingRequiredMixin,
    TenantRequiredMixin,
)
from nsuite_core.utils.dates import financial_year_for
from nsuite_core.utils.text import amount_in_words

from nmed.ledger.models import PaymentAllocation, PaymentVoucher
from nmed.ledger.services import InvoiceAllocation, post_voucher
from nmed.tenants.models import InvoiceSequence

from .forms import (
    SalesEntryForm,
    SalesLineFormSet,
    SalesPaymentForm,
    SalesReturnForm,
    SalesReturnLineFormSet,
    customer_current_balance,
)
from .models import SalesInvoice, SalesReturn
from .payment_status import ZERO_MONEY, annotate_sales_invoices, attach_payment_summary
from .pdf_service import PdfResponseMixin
from .return_service import ReturnLine, post_sales_return
from .services import SalesLine, calculate_invoice_amounts, post_sale
from .tax_service import calculate_sales_line


class SalesListView(TenantRequiredMixin, ListView):
    model = SalesInvoice
    template_name = "nmed/billing/list.html"
    context_object_name = "invoices"
    page_size = 50

    def get_queryset(self):
        queryset = annotate_sales_invoices(
            super().get_queryset().select_related("customer")
        ).order_by("-bill_date", "-created_at", "-pk")
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(
                Q(bill_number__icontains=search) | Q(customer__name__icontains=search)
            )
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        all_invoices = list(context["invoices"])
        status_filter = self.request.GET.get("status", "all").lower()
        if status_filter not in ("all", "due", "partial", "paid", "pending", "returned"):
            status_filter = "all"

        total_billed = ZERO_MONEY
        total_paid = ZERO_MONEY
        total_due = ZERO_MONEY
        counts = {"all": 0, "due": 0, "partial": 0, "paid": 0, "pending": 0, "returned": 0}
        filtered = []

        for invoice in all_invoices:
            summary = attach_payment_summary(invoice, today=today)
            if invoice.status == SalesInvoice.Status.FINAL:
                total_billed += invoice.net_amount
                total_paid += summary.paid_amount
                total_due += summary.outstanding_amount
            counts["all"] += 1
            key = summary.status.lower()
            if key in counts:
                counts[key] += 1
            if summary.status in ("DUE", "PARTIAL"):
                counts["pending"] += 1

            if (
                status_filter == "all"
                or (status_filter == "pending" and summary.status in ("DUE", "PARTIAL"))
                or key == status_filter
            ):
                filtered.append(invoice)

        paginator = Paginator(filtered, self.page_size)
        page_obj = paginator.get_page(self.request.GET.get("page"))
        context.update(
            invoices=page_obj.object_list,
            paginator=paginator,
            page_obj=page_obj,
            is_paginated=page_obj.has_other_pages(),
            status_filter=status_filter,
            search=self.request.GET.get("q", "").strip(),
            summary_total_billed=total_billed,
            summary_total_paid=total_paid,
            summary_total_due=total_due,
            status_counts=counts,
        )
        return context


class SalesDetailView(TenantRequiredMixin, DetailView):
    model = SalesInvoice
    template_name = "nmed/billing/detail.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return annotate_sales_invoices(
            super().get_queryset().select_related("customer").prefetch_related("items")
        )

    def get_context_data(self, **kwargs):
        payment_summary = attach_payment_summary(self.object)
        allocations = (
            PaymentAllocation.objects.filter(invoice=self.object)
            .select_related("voucher")
            .order_by("voucher__voucher_date", "created_at")
        )
        credit_notes = (
            SalesReturn.objects.filter(
                original_invoice=self.object, status=SalesReturn.Status.FINAL
            ).order_by("credit_note_date", "created_at")
        )
        return super().get_context_data(
            amount_words=amount_in_words(self.object.net_amount),
            payment_summary=payment_summary,
            payment_allocations=allocations,
            credit_notes=credit_notes,
            **kwargs,
        )


class SalesPrintView(TenantRequiredMixin, DetailView):
    model = SalesInvoice
    template_name = "nmed/billing/print.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return super().get_queryset().filter(status=SalesInvoice.Status.FINAL).prefetch_related("items")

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


def next_bill_number_preview(tenant, bill_date=None) -> str:
    """Return the expected next sales invoice number without locking or incrementing."""
    year = financial_year_for(bill_date or timezone.localdate())
    sequence = InvoiceSequence.objects.filter(
        tenant=tenant, financial_year=year, series_type=InvoiceSequence.SeriesType.SALE
    ).first()
    prefix = sequence.prefix if sequence else tenant.invoice_prefix
    next_number = (sequence.last_number if sequence else 0) + 1
    return f"{prefix}-{year}-{next_number:04d}"


class SalesCreateView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/billing/form.html"

    def get(self, request):
        initial = {"invoice_type": request.user.tenant.default_invoice_type}
        customer_id = request.GET.get("customer", "").strip()
        form = SalesEntryForm(initial=initial)
        if customer_id:
            if form.fields["customer"].queryset.filter(pk=customer_id).exists():
                form.initial["customer"] = customer_id
        return render(request, self.template_name, {
            "form": form,
            "formset": SalesLineFormSet(prefix="lines"),
            "next_bill_number": next_bill_number_preview(request.user.tenant),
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
                url = reverse("sales_detail", args=[invoice.pk])
                if request.POST.get("intent") == "print":
                    return redirect(f"{url}?print=1")
                return redirect(url)
        return render(request, self.template_name, {
            "form": form,
            "formset": formset,
            "next_bill_number": next_bill_number_preview(request.user.tenant),
        })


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
        credit_limit_blocked = bool(
            limit_exceeded
            and tenant.enforce_credit_limit
            and form.cleaned_data["payment_mode"] == SalesInvoice.PaymentMode.CREDIT
        )
        return JsonResponse({
            "gross": f"{totals.gross:.2f}", "discount": f"{totals.line_discount + totals.bill_discount:.2f}",
            "taxable": f"{totals.taxable:.2f}", "cgst": f"{totals.cgst:.2f}", "sgst": f"{totals.sgst:.2f}",
            "igst": f"{totals.igst:.2f}", "round_off": f"{totals.round_off:.2f}", "net": f"{totals.net:.2f}",
            "current_balance": f"{balance:.2f}", "projected_balance": f"{projected:.2f}",
            "credit_limit": f"{customer.credit_limit:.2f}",
            "credit_limit_exceeded": limit_exceeded,
            "credit_limit_blocked": credit_limit_blocked,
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
        return super().get_queryset().select_related("original_invoice").prefetch_related("items")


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


class SalesPaymentCreateView(AccountantRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/billing/record_payment.html"

    def get_invoice(self):
        return get_object_or_404(
            annotate_sales_invoices(
                SalesInvoice.objects.filter(status=SalesInvoice.Status.FINAL).select_related("customer")
            ),
            pk=self.kwargs["pk"],
        )

    def get_next_url(self, request, invoice):
        candidate = request.POST.get("next") or request.GET.get("next") or ""
        if candidate and url_has_allowed_host_and_scheme(
            candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return candidate
        return reverse("sales_detail", args=[invoice.pk])

    def get(self, request, pk):
        invoice = self.get_invoice()
        payment = attach_payment_summary(invoice)
        next_url = self.get_next_url(request, invoice)
        if invoice.payment_mode != SalesInvoice.PaymentMode.CREDIT:
            messages.info(request, f"Bill {invoice.bill_number} was recorded as {invoice.get_payment_mode_display()} and is already settled.")
            return redirect(next_url)
        if payment.outstanding_amount <= ZERO_MONEY:
            messages.info(request, f"Bill {invoice.bill_number} has no pending balance.")
            return redirect(next_url)
        form = SalesPaymentForm(invoice=invoice, outstanding=payment.outstanding_amount)
        allocations = (
            PaymentAllocation.objects.filter(invoice=invoice)
            .select_related("voucher")
            .order_by("-voucher__voucher_date", "-created_at")
        )
        half_amount = (payment.outstanding_amount / Decimal("2")).quantize(Decimal("0.01"))
        return render(request, self.template_name, {
            "invoice": invoice,
            "payment": payment,
            "form": form,
            "payment_allocations": allocations,
            "half_amount": half_amount if payment.outstanding_amount >= Decimal("1.00") else None,
            "next_url": next_url,
        })

    def post(self, request, pk):
        invoice = self.get_invoice()
        payment = attach_payment_summary(invoice)
        next_url = self.get_next_url(request, invoice)
        if invoice.payment_mode != SalesInvoice.PaymentMode.CREDIT or payment.outstanding_amount <= ZERO_MONEY:
            messages.info(request, f"Bill {invoice.bill_number} has no pending balance.")
            return redirect(next_url)
        form = SalesPaymentForm(request.POST, invoice=invoice, outstanding=payment.outstanding_amount)
        if form.is_valid():
            amount = form.cleaned_data["amount"]
            narration = form.cleaned_data["narration"] or f"Payment against {invoice.bill_number}"
            try:
                voucher = post_voucher(
                    submission_key=form.cleaned_data["submission_key"],
                    party_id=invoice.customer_id,
                    voucher_type=PaymentVoucher.VoucherType.RECEIPT,
                    voucher_date=form.cleaned_data["voucher_date"],
                    amount=amount,
                    payment_mode=form.cleaned_data["payment_mode"],
                    reference_no=form.cleaned_data["reference_no"],
                    bank_name=form.cleaned_data["bank_name"],
                    narration=narration,
                    allocations=(InvoiceAllocation(invoice.pk, amount),),
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    f"Receipt {voucher.voucher_number} of ₹{amount:.2f} recorded for bill {invoice.bill_number}.",
                )
                return redirect(next_url)
        allocations = (
            PaymentAllocation.objects.filter(invoice=invoice)
            .select_related("voucher")
            .order_by("-voucher__voucher_date", "-created_at")
        )
        half_amount = (payment.outstanding_amount / Decimal("2")).quantize(Decimal("0.01"))
        return render(request, self.template_name, {
            "invoice": invoice,
            "payment": payment,
            "form": form,
            "payment_allocations": allocations,
            "half_amount": half_amount if payment.outstanding_amount >= Decimal("1.00") else None,
            "next_url": next_url,
        })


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
