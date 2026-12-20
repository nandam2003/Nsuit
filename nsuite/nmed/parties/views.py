from decimal import Decimal

from django.db import transaction
from django.db.models import DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import DetailView
from nsuite_core.master_views import MasterCreateView, MasterListView, MasterUpdateView
from nsuite_core.permissions import TenantRequiredMixin

from nmed.billing.models import SalesInvoice, SalesReturn
from nmed.billing.payment_status import (
    ZERO_MONEY,
    annotate_sales_invoices,
    attach_payment_summary,
    customer_pending_map,
)
from nmed.ledger.models import PartyLedgerEntry, PaymentVoucher

from .forms import PartyForm
from .models import Party

CUSTOMER_TYPES = (Party.PartyType.MEDICAL_SHOP, Party.PartyType.DOCTOR, Party.PartyType.BOTH)
SUPPLIER_TYPES = (Party.PartyType.SUPPLIER, Party.PartyType.BOTH)


class PartyListView(MasterListView):
    model = Party
    ordering = ["name", "pk"]
    paginate_by = 50
    search_fields = ("name", "phone", "gstin")
    title = "Customers"
    create_url = "party_create"
    update_url = "party_update"

    def get_party_filter(self):
        return "supplier" if self.request.GET.get("type") == "supplier" else "customer"

    def get_template_names(self):
        if self.get_party_filter() == "customer":
            return ["nmed/parties/customer_list.html"]
        return [self.template_name]

    def get_queryset(self):
        queryset = super().get_queryset()
        types = SUPPLIER_TYPES if self.get_party_filter() == "supplier" else CUSTOMER_TYPES
        return queryset.filter(party_type__in=types)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        party_filter = self.get_party_filter()
        context.update(
            title="Suppliers" if party_filter == "supplier" else "Customers",
            party_filter=party_filter,
            party_label=party_filter,
        )
        if party_filter == "customer":
            records = list(context["records"])
            stats = customer_pending_map(
                tenant_id=self.request.user.tenant_id,
                customer_ids=[party.pk for party in records],
            )
            default_stat = {
                "invoice_count": 0,
                "pending_count": 0,
                "pending_total": ZERO_MONEY,
                "overdue_count": 0,
            }
            for party in records:
                party.stats = stats.get(party.pk, default_stat)
            context["records"] = records
        return context


class CustomerOverviewView(TenantRequiredMixin, DetailView):
    model = Party
    template_name = "nmed/parties/customer_overview.html"
    context_object_name = "customer"

    def get_queryset(self):
        return super().get_queryset().filter(party_type__in=CUSTOMER_TYPES)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        customer = self.object
        today = timezone.localdate()

        money = DecimalField(max_digits=14, decimal_places=2)
        zero = Value(Decimal("0"), output_field=money)
        ledger_agg = PartyLedgerEntry.objects.filter(
            party=customer, entry_date__lte=today
        ).aggregate(
            total_debit=Coalesce(Sum("debit"), zero),
            total_credit=Coalesce(Sum("credit"), zero),
        )
        opening = (
            customer.opening_balance
            if not customer.opening_balance_date or customer.opening_balance_date <= today
            else Decimal("0.00")
        )
        ledger_balance = opening + ledger_agg["total_debit"] - ledger_agg["total_credit"]

        all_invoices = list(
            annotate_sales_invoices(
                SalesInvoice.objects.filter(customer=customer).select_related("customer")
            ).order_by("-bill_date", "-created_at")
        )

        status_filter = self.request.GET.get("status", "all").lower()
        if status_filter not in ("all", "due", "partial", "paid", "returned"):
            status_filter = "all"

        total_billed = ZERO_MONEY
        total_paid = ZERO_MONEY
        pending_total = ZERO_MONEY
        overdue_total = ZERO_MONEY
        overdue_count = 0
        counts = {"all": 0, "due": 0, "partial": 0, "paid": 0, "returned": 0}
        pending_invoices = []
        filtered_invoices = []

        for invoice in all_invoices:
            summary = attach_payment_summary(invoice, today=today)
            if invoice.status == SalesInvoice.Status.FINAL:
                total_billed += invoice.net_amount
                total_paid += summary.paid_amount
                if summary.outstanding_amount > ZERO_MONEY:
                    pending_total += summary.outstanding_amount
                    pending_invoices.append(invoice)
                    if summary.is_overdue:
                        overdue_total += summary.outstanding_amount
                        overdue_count += 1
            counts["all"] += 1
            key = summary.status.lower()
            if key in counts:
                counts[key] += 1
            if status_filter == "all" or key == status_filter:
                filtered_invoices.append(invoice)

        pending_invoices.sort(key=lambda inv: (inv.bill_date, inv.bill_number))

        vouchers = (
            PaymentVoucher.objects.filter(party=customer)
            .prefetch_related("allocations__invoice")
            .order_by("-voucher_date", "-created_at")[:25]
        )
        credit_notes = (
            SalesReturn.objects.filter(customer=customer, status=SalesReturn.Status.FINAL)
            .select_related("original_invoice")
            .order_by("-credit_note_date", "-created_at")[:15]
        )

        credit_pct = None
        if customer.credit_limit and customer.credit_limit > 0:
            credit_pct = min(int((max(ledger_balance, ZERO_MONEY) / customer.credit_limit) * 100), 999)

        context.update(
            party_filter="customer",
            ledger_balance=ledger_balance,
            opening_balance_effective=opening,
            total_billed=total_billed,
            total_paid=total_paid,
            pending_total=pending_total,
            pending_count=len(pending_invoices),
            overdue_total=overdue_total,
            overdue_count=overdue_count,
            status_counts=counts,
            status_filter=status_filter,
            pending_invoices=pending_invoices,
            invoices=filtered_invoices,
            vouchers=vouchers,
            credit_notes=credit_notes,
            credit_pct=credit_pct,
        )
        return context


class PartyFormContextMixin:
    def get_party_filter(self):
        value = self.request.GET.get("type")
        return value if value in ("customer", "supplier") else None

    def get_initial(self):
        initial = super().get_initial()
        if self.object is None and self.get_party_filter():
            initial["party_type"] = (
                Party.PartyType.SUPPLIER if self.get_party_filter() == "supplier"
                else Party.PartyType.MEDICAL_SHOP
            )
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        party_filter = self.get_party_filter()
        if party_filter:
            action = "Edit" if self.object else "Add"
            context["title"] = f"{action} {party_filter}"
            context["party_filter"] = party_filter
            context["return_url"] = f"{reverse('party_list')}?type={party_filter}"
        return context

    def get_success_url(self):
        party_filter = self.get_party_filter()
        if not party_filter:
            return super().get_success_url()
        if party_filter == "customer" and not self.object.is_customer:
            party_filter = "supplier"
        elif party_filter == "supplier" and not self.object.is_supplier:
            party_filter = "customer"
        return f"{reverse('party_list')}?type={party_filter}"


class PartyCreateView(PartyFormContextMixin, MasterCreateView):
    model = Party
    form_class = PartyForm
    title = "Add customer or supplier"
    success_url = reverse_lazy("party_list")


class PartyUpdateView(PartyFormContextMixin, MasterUpdateView):
    model = Party
    form_class = PartyForm
    title = "Edit customer or supplier"
    success_url = reverse_lazy("party_list")

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset.select_for_update() if self.request.method == "POST" else queryset

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)
