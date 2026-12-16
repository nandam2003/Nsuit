from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import SuspiciousOperation, ValidationError
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import FormView, ListView
from nsuite_core.permissions import AdminRequiredMixin, BillingRequiredMixin, TenantRequiredMixin

from nmed.catalog.models import Product
from nmed.purchasing.models import PurchaseInvoice, PurchaseItem

from .forms import BatchSaleRateForm, OpeningStockEntryForm
from .models import Batch, QuarantinedStock
from .services import receive_opening_stock, release_quarantined_stock, update_batch_sale_rate


class InventoryListView(TenantRequiredMixin, ListView):
    model = Product
    template_name = "nmed/inventory/product_list.html"
    context_object_name = "products"

    def get_queryset(self):
        batches = Q(batches__tenant_id=self.request.user.tenant_id, batches__current_qty__gt=0)
        queryset = (
            super()
            .get_queryset()
            .filter(is_composite=False)
            .select_related("manufacturer")
            .annotate(
                total_qty=Sum("batches__current_qty", filter=batches, default=0),
                batch_count=Count("batches", filter=batches),
            )
        )
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(name__icontains=query)
        return queryset.order_by("name", "pk")


class BatchListView(TenantRequiredMixin, ListView):
    model = Batch
    template_name = "nmed/inventory/batch_list.html"
    context_object_name = "batches"
    search_field = "product__name__icontains"

    def get_queryset(self):
        queryset = super().get_queryset().select_related("tenant", "product", "product__manufacturer")
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(**{self.search_field: query})
        status = self.request.GET.get("status", "")
        if status:
            today = timezone.localdate()
            tenant = self.request.user.tenant
            critical = today + timedelta(days=tenant.critical_expiry_days)
            short = today + timedelta(days=tenant.short_expiry_days)
            queryset = queryset.filter(current_qty__gt=0)
            if status == "expired":
                queryset = queryset.filter(expiry_date__lt=today)
            elif status == "critical":
                queryset = queryset.filter(expiry_date__gte=today, expiry_date__lte=critical)
            elif status == "short":
                queryset = queryset.filter(expiry_date__gt=critical, expiry_date__lte=short)
            else:
                raise SuspiciousOperation("Unknown expiry status.")
        return queryset.order_by("expiry_date", "product__name", "batch_number")


class ProductBatchListView(BatchListView):
    search_field = "batch_number__icontains"

    @cached_property
    def product(self):
        return get_object_or_404(Product.objects.select_related("manufacturer"), pk=self.kwargs["pk"])

    def get_queryset(self):
        return super().get_queryset().filter(product=self.product, current_qty__gt=0)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["product"] = self.product
        context["total_qty"] = Batch.objects.filter(
            product=self.product, current_qty__gt=0
        ).aggregate(total=Sum("current_qty", default=0))["total"]
        return context


class OpeningStockView(AdminRequiredMixin, TenantRequiredMixin, FormView):
    form_class = OpeningStockEntryForm
    template_name = "core/master_form.html"
    success_url = reverse_lazy("batch_list")

    def get_context_data(self, **kwargs):
        return super().get_context_data(title="Enter opening stock", **kwargs)

    def form_valid(self, form):
        try:
            receive_opening_stock(
                submission_key=form.cleaned_data["submission_key"],
                product_id=form.cleaned_data["product"].pk,
                batch_number=form.cleaned_data["batch_number"],
                expiry_date=form.cleaned_data["expiry"],
                mrp=form.cleaned_data["mrp"],
                purchase_rate=form.cleaned_data["purchase_rate"],
                sale_rate=form.cleaned_data["sale_rate"],
                quantity=form.cleaned_data["quantity"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        return super().form_valid(form)


class BatchSaleRateView(BillingRequiredMixin, TenantRequiredMixin, FormView):
    form_class = BatchSaleRateForm
    template_name = "core/master_form.html"
    success_url = reverse_lazy("batch_list")

    @cached_property
    def batch(self):
        return get_object_or_404(Batch.objects.select_related("product"), pk=self.kwargs["pk"])

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["initial"] = {"sale_rate": self.batch.sale_rate}
        return kwargs

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            title=f"Sale rate: {self.batch.product.name} / {self.batch.batch_number}", **kwargs
        )

    def form_valid(self, form):
        try:
            update_batch_sale_rate(
                batch_id=self.batch.pk, sale_rate=form.cleaned_data["sale_rate"]
            )
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Batch sale rate updated.")
        return super().form_valid(form)


class QuarantinedStockListView(TenantRequiredMixin, ListView):
    model = QuarantinedStock
    template_name = "nmed/inventory/quarantine.html"
    context_object_name = "holdings"

    def get_queryset(self):
        return super().get_queryset().filter(released_at__isnull=True).select_related(
            "batch", "batch__product"
        ).order_by("created_at")


class QuarantinedStockReleaseView(AdminRequiredMixin, TenantRequiredMixin, View):
    def post(self, request, pk):
        try:
            release_quarantined_stock(pk)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        else:
            messages.success(request, "Returned stock released to sellable inventory.")
        return redirect("quarantined_stock_list")


class ExpiryReturnChoicesView(BillingRequiredMixin, TenantRequiredMixin, View):
    def get(self, request, pk):
        batch = get_object_or_404(
            Batch.objects.select_related("product"), pk=pk, product__tenant_id=request.user.tenant_id
        )
        items = PurchaseItem.objects.filter(
            batch=batch, invoice__tenant_id=request.user.tenant_id, invoice__status=PurchaseInvoice.Status.FINAL
        ).select_related("invoice", "invoice__supplier").order_by("-invoice__bill_date")
        return render(request, "nmed/inventory/expiry_return_choices.html", {"batch": batch, "items": items})
