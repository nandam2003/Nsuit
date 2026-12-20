from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, ListView
from nsuite_core.permissions import BillingRequiredMixin, TenantRequiredMixin
from nsuite_core.utils.text import amount_in_words

from nmed.billing.pdf_service import PdfResponseMixin
from nmed.inventory.models import Batch

from .forms import (
    PurchaseEntryForm,
    PurchaseLineFormSet,
    PurchaseReturnForm,
    PurchaseReturnLineFormSet,
    UnlinkedExpiryReturnForm,
)
from .models import PurchaseInvoice, PurchaseReturn
from .return_service import PurchaseReturnLine, post_purchase_return, post_unlinked_expiry_return
from .services import PurchaseLine, receive_purchase


class PurchaseListView(TenantRequiredMixin, ListView):
    model = PurchaseInvoice
    template_name = "nmed/purchasing/list.html"
    context_object_name = "invoices"
    paginate_by = 50

    def get_queryset(self):
        return super().get_queryset().select_related("supplier").order_by("-bill_date", "-created_at", "-pk")


class PurchaseDetailView(TenantRequiredMixin, DetailView):
    model = PurchaseInvoice
    template_name = "nmed/purchasing/detail.html"
    context_object_name = "invoice"

    def get_queryset(self):
        return super().get_queryset().select_related("supplier").prefetch_related("items")


class PurchaseCreateView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/purchasing/form.html"

    def get(self, request):
        return render(request, self.template_name, {
            "form": PurchaseEntryForm(), "formset": PurchaseLineFormSet(prefix="lines")
        })

    def post(self, request):
        form = PurchaseEntryForm(request.POST)
        formset = PurchaseLineFormSet(request.POST, prefix="lines")
        if form.is_valid() and formset.is_valid():
            lines = [
                PurchaseLine(
                    product_id=data["product"].pk, batch_number=data["batch_number"],
                    expiry_date=data["expiry"], mrp=data["mrp"], quantity=data["quantity"],
                    free_quantity=data["free_quantity"], rate=data["purchase_rate"],
                    sale_rate=data["sale_rate"], discount_pct=data["discount_pct"], gst_rate=data["gst_rate"],
                )
                for data in formset.cleaned_data if data
            ]
            try:
                invoice = receive_purchase(
                    supplier_id=form.cleaned_data["supplier"].pk,
                    bill_date=form.cleaned_data["bill_date"],
                    supplier_invoice_no=form.cleaned_data["supplier_invoice_no"],
                    supplier_invoice_date=form.cleaned_data["supplier_invoice_date"],
                    invoice_type=form.cleaned_data["invoice_type"],
                    payment_mode=form.cleaned_data["payment_mode"], lines=lines,
                    rate_inclusive=form.cleaned_data["rate_inclusive"],
                    freight=form.cleaned_data["freight"], adjustment=form.cleaned_data["adjustment"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("purchase_detail", pk=invoice.pk)
        return render(request, self.template_name, {"form": form, "formset": formset})


class PurchaseReturnListView(TenantRequiredMixin, ListView):
    model = PurchaseReturn
    template_name = "nmed/purchasing/returns.html"
    context_object_name = "returns"

    def get_queryset(self):
        return super().get_queryset().select_related("original_invoice", "supplier").order_by(
            "-debit_note_date", "-created_at", "-pk"
        )


class PurchaseReturnDetailView(TenantRequiredMixin, DetailView):
    model = PurchaseReturn
    template_name = "nmed/purchasing/return_detail.html"
    context_object_name = "debit_note"

    def get_queryset(self):
        return (
            super().get_queryset()
            .select_related("original_invoice", "supplier")
            .prefetch_related("items")
        )


class PurchaseReturnPrintView(PurchaseReturnDetailView):
    template_name = "nmed/billing/return_print.html"

    def get_queryset(self):
        return super().get_queryset().filter(status=PurchaseReturn.Status.FINAL)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        note = self.object
        context.update(
            document_type="Debit Note",
            number=note.debit_note_number,
            document_date=note.debit_note_date,
            reference=note.original_invoice.bill_number if note.original_invoice_id else "",
            agency=note.agency_snapshot,
            party=note.supplier_snapshot,
            amount_words=amount_in_words(note.net_amount),
            lines=[
                {
                    "product": item.product_name, "batch": item.batch_number, "expiry": item.expiry_date,
                    "quantity": item.qty, "free": item.free_qty, "unit": item.billing_unit_label,
                    "taxable": item.taxable_value, "gst": item.gst_rate, "cgst": item.cgst_amount,
                    "sgst": item.sgst_amount, "igst": item.igst_amount, "total": item.line_total,
                }
                for item in note.items.all()
            ],
            taxable=note.taxable_amount, cgst=note.cgst_amount, sgst=note.sgst_amount,
            igst=note.igst_amount, total=note.net_amount,
        )
        return context


class PurchaseReturnPdfView(PdfResponseMixin, PurchaseReturnPrintView):
    pass


class PurchaseReturnCreateView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/purchasing/return_form.html"

    def get_invoice(self):
        return get_object_or_404(
            PurchaseInvoice.objects.filter(status=PurchaseInvoice.Status.FINAL), pk=self.kwargs["invoice_pk"]
        )

    def get(self, request, invoice_pk):
        invoice = self.get_invoice()
        return render(request, self.template_name, {
            "invoice": invoice, "form": PurchaseReturnForm(),
            "formset": PurchaseReturnLineFormSet(prefix="lines", form_kwargs={"invoice": invoice}),
        })

    def post(self, request, invoice_pk):
        invoice = self.get_invoice()
        form = PurchaseReturnForm(request.POST)
        formset = PurchaseReturnLineFormSet(request.POST, prefix="lines", form_kwargs={"invoice": invoice})
        if form.is_valid() and formset.is_valid():
            lines = [
                PurchaseReturnLine(
                    original_item_id=data["item"].pk, quantity=data["quantity"], free_quantity=data["free_quantity"]
                )
                for data in formset.cleaned_data if data
            ]
            try:
                debit_note = post_purchase_return(
                    submission_key=form.cleaned_data["submission_key"], invoice_id=invoice.pk,
                    return_date=form.cleaned_data["return_date"], reason=form.cleaned_data["reason"],
                    notes=form.cleaned_data["notes"], lines=lines,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("purchase_return_detail", pk=debit_note.pk)
        return render(request, self.template_name, {"invoice": invoice, "form": form, "formset": formset})


class UnlinkedExpiryReturnView(BillingRequiredMixin, TenantRequiredMixin, View):
    template_name = "nmed/purchasing/unlinked_expiry_return.html"

    def get_batch(self):
        return get_object_or_404(
            Batch.objects.select_related("product").filter(
                expiry_date__lt=timezone.localdate(), current_qty__gt=0,
                product__tenant_id=self.request.user.tenant_id,
            ),
            pk=self.kwargs["batch_pk"],
        )

    def get(self, request, batch_pk):
        batch = self.get_batch()
        return render(request, self.template_name, {
            "batch": batch, "form": UnlinkedExpiryReturnForm(batch=batch)
        })

    def post(self, request, batch_pk):
        batch = self.get_batch()
        form = UnlinkedExpiryReturnForm(request.POST, batch=batch)
        if form.is_valid():
            try:
                note = post_unlinked_expiry_return(
                    submission_key=form.cleaned_data["submission_key"], batch_id=batch.pk,
                    supplier_id=form.cleaned_data["supplier"].pk, return_date=form.cleaned_data["return_date"],
                    quantity=form.cleaned_data["quantity"],
                    rate=form.cleaned_data["rate"], discount_pct=form.cleaned_data["discount_pct"],
                    gst_rate=form.cleaned_data["gst_rate"], invoice_type=form.cleaned_data["invoice_type"],
                    notes=form.cleaned_data["notes"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("purchase_return_detail", pk=note.pk)
        return render(request, self.template_name, {"batch": batch, "form": form})
