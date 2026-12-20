from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import ListView, TemplateView
from nsuite_core.permissions import AccountantRequiredMixin, TenantRequiredMixin

from nmed.billing.models import SalesInvoice, SalesReturn
from nmed.parties.models import Party
from nmed.purchasing.models import PurchaseInvoice, PurchaseReturn

from .forms import VoucherForm
from .models import PaymentVoucher
from .services import InvoiceAllocation, post_voucher


class VoucherListView(AccountantRequiredMixin, TenantRequiredMixin, ListView):
    model = PaymentVoucher
    template_name = "nmed/ledger/vouchers.html"
    context_object_name = "vouchers"
    paginate_by = 50

    def get_queryset(self):
        return super().get_queryset().select_related("party").order_by("-voucher_date", "-created_at", "-pk")


class VoucherCreateView(AccountantRequiredMixin, TenantRequiredMixin, View):
    template_name = "core/master_form.html"
    success_url = reverse_lazy("voucher_list")

    def get(self, request):
        form = VoucherForm()
        voucher_type = request.GET.get("type", "").strip()
        if voucher_type in PaymentVoucher.VoucherType.values:
            form.initial["voucher_type"] = voucher_type
        party_id = request.GET.get("party", "").strip()
        if party_id and form.fields["party"].queryset.filter(pk=party_id).exists():
            form.initial["party"] = party_id
        invoice_id = request.GET.get("invoice", "").strip()
        if invoice_id:
            inv = form.fields["invoice"].queryset.filter(pk=invoice_id).first()
            if inv:
                form.initial.setdefault("voucher_type", PaymentVoucher.VoucherType.RECEIPT)
                form.initial.setdefault("party", str(inv.customer_id))
                form.initial["invoice"] = str(inv.pk)
        purchase_invoice_id = request.GET.get("purchase_invoice", "").strip()
        if purchase_invoice_id:
            pinv = form.fields["purchase_invoice"].queryset.filter(pk=purchase_invoice_id).first()
            if pinv:
                form.initial.setdefault("voucher_type", PaymentVoucher.VoucherType.PAYMENT)
                form.initial.setdefault("party", str(pinv.supplier_id))
                form.initial["purchase_invoice"] = str(pinv.pk)
        return render(request, self.template_name, {"form": form, "title": "Payment / receipt", "view": self})

    def post(self, request):
        form = VoucherForm(request.POST)
        if form.is_valid():
            invoice = form.cleaned_data["invoice"]
            allocations = ()
            if invoice:
                allocations = (InvoiceAllocation(invoice.pk, form.cleaned_data["allocation_amount"]),)
            purchase = form.cleaned_data["purchase_invoice"]
            purchase_allocations = ()
            if purchase:
                purchase_allocations = (
                    InvoiceAllocation(purchase.pk, form.cleaned_data["purchase_allocation_amount"]),
                )
            try:
                post_voucher(
                    submission_key=form.cleaned_data["submission_key"],
                    party_id=form.cleaned_data["party"].pk, voucher_type=form.cleaned_data["voucher_type"],
                    voucher_date=form.cleaned_data["voucher_date"], amount=form.cleaned_data["amount"],
                    payment_mode=form.cleaned_data["payment_mode"], reference_no=form.cleaned_data["reference_no"],
                    bank_name=form.cleaned_data["bank_name"], narration=form.cleaned_data["narration"],
                    allocations=allocations,
                    purchase_allocations=purchase_allocations,
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return redirect("voucher_list")
        return render(request, self.template_name, {"form": form, "title": "Payment / receipt", "view": self})


class OutstandingView(AccountantRequiredMixin, TenantRequiredMixin, TemplateView):
    template_name = "nmed/ledger/outstanding.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        tenant_id = self.request.user.tenant_id
        today = timezone.localdate()
        money = DecimalField(max_digits=14, decimal_places=2)
        zero = Value(Decimal("0"), output_field=money)
        ledger_filter = Q(ledger_entries__tenant_id=tenant_id, ledger_entries__entry_date__lte=today)
        parties = Party.objects.annotate(
            total_debit=Coalesce(Sum("ledger_entries__debit", filter=ledger_filter), zero),
            total_credit=Coalesce(Sum("ledger_entries__credit", filter=ledger_filter), zero),
        ).order_by("name")
        context["party_balances"] = [
            (
                party,
                (party.opening_balance if not party.opening_balance_date or party.opening_balance_date <= today else 0)
                + party.total_debit - party.total_credit,
            )
            for party in parties
        ]
        invoices = SalesInvoice.objects.filter(
            status=SalesInvoice.Status.FINAL, payment_mode=SalesInvoice.PaymentMode.CREDIT, bill_date__lte=today
        ).select_related("customer").annotate(
            allocated=Coalesce(
                Sum(
                    "payment_allocations__amount",
                    filter=Q(
                        payment_allocations__tenant_id=tenant_id,
                        payment_allocations__voucher__tenant_id=tenant_id,
                        payment_allocations__voucher__voucher_date__lte=today,
                    ),
                ),
                zero,
            )
        ).order_by("bill_date", "bill_number")
        returns = {
            entry["original_invoice_id"]: entry["total"]
            for entry in SalesReturn.objects.filter(status=SalesReturn.Status.FINAL, credit_note_date__lte=today)
            .values("original_invoice_id").annotate(total=Sum("net_amount"))
        }
        ageing = []
        for invoice in invoices:
            outstanding = invoice.net_amount - invoice.allocated - returns.get(invoice.pk, Decimal("0"))
            if outstanding > 0:
                days = max((today - invoice.bill_date).days, 0)
                bucket = "0-30" if days <= 30 else "31-60" if days <= 60 else "60+"
                ageing.append((invoice, outstanding, days, bucket))
        context["ageing"] = ageing
        purchases = PurchaseInvoice.objects.filter(
            status=PurchaseInvoice.Status.FINAL, payment_mode=PurchaseInvoice.PaymentMode.CREDIT,
            bill_date__lte=today,
        ).select_related("supplier").annotate(
            allocated=Coalesce(
                Sum(
                    "payment_allocations__amount",
                    filter=Q(
                        payment_allocations__tenant_id=tenant_id,
                        payment_allocations__voucher__tenant_id=tenant_id,
                        payment_allocations__voucher__voucher_date__lte=today,
                    ),
                ),
                zero,
            )
        ).order_by("bill_date", "bill_number")
        purchase_returns = {
            entry["original_invoice_id"]: entry["total"]
            for entry in PurchaseReturn.objects.filter(
                status=PurchaseReturn.Status.FINAL,
                original_invoice_id__isnull=False,
                debit_note_date__lte=today,
            )
            .values("original_invoice_id").annotate(total=Sum("net_amount"))
        }
        purchase_ageing = []
        for invoice in purchases:
            outstanding = invoice.net_amount - invoice.allocated - purchase_returns.get(invoice.pk, Decimal("0"))
            if outstanding > 0:
                days = max((today - invoice.bill_date).days, 0)
                bucket = "0-30" if days <= 30 else "31-60" if days <= 60 else "60+"
                purchase_ageing.append((invoice, outstanding, days, bucket))
        context["purchase_ageing"] = purchase_ageing
        unlinked_purchase_returns = list(
            PurchaseReturn.objects.filter(
                status=PurchaseReturn.Status.FINAL,
                original_invoice__isnull=True,
                debit_note_date__lte=today,
            )
            .select_related("supplier")
            .order_by("debit_note_date", "debit_note_number")
        )
        context["unlinked_purchase_returns"] = unlinked_purchase_returns
        context["unlinked_purchase_return_total"] = sum(
            (note.net_amount for note in unlinked_purchase_returns), Decimal("0.00")
        )
        return context
