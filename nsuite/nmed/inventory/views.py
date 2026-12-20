from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import SuspiciousOperation, ValidationError
from django.core.paginator import Paginator
from django.db.models import (
    Case,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    When,
)
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import FormView, ListView
from nsuite_core.permissions import AdminRequiredMixin, BillingRequiredMixin, TenantRequiredMixin

from nmed.catalog.models import Product, ProductComponent
from nmed.purchasing.models import PurchaseInvoice, PurchaseItem

from .alerts import expiry_counts
from .forms import BatchSaleRateForm, OpeningStockEntryForm
from .models import Batch, QuarantinedStock
from .reorder_service import reorder_suggestions
from .services import receive_opening_stock, release_quarantined_stock, update_batch_sale_rate


def _format_inr(amount: Decimal) -> str:
    """Format a Decimal rupee amount using Indian digit grouping (no decimals)."""
    rounded = int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    sign = "-" if rounded < 0 else ""
    digits = str(abs(rounded))
    if len(digits) <= 3:
        return f"{sign}₹{digits}"
    last_three = digits[-3:]
    rest = digits[:-3]
    groups = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    groups.reverse()
    return f"{sign}₹{','.join(groups)},{last_three}"


def _inventory_kpis(tenant, today):
    value_expr = ExpressionWrapper(
        F("current_qty") * F("purchase_rate"),
        output_field=DecimalField(max_digits=18, decimal_places=4),
    )
    total_value = (
        Batch.objects.filter(current_qty__gt=0, product__is_composite=False)
        .aggregate(total=Sum(value_expr, default=Decimal("0")))["total"]
        or Decimal("0")
    )
    alerts = expiry_counts(tenant, today)
    return {
        "total_stock_value": total_value,
        "total_stock_value_display": _format_inr(total_value),
        "expiry_summary": alerts,
    }


def _batch_is_sellable(batch, today) -> bool:
    return batch.current_qty > 0 and not batch.quarantine and batch.expiry_date >= today


def _build_standard_row(product, batches, today):
    sellable_qty = 0
    expired_qty = 0
    quarantined_qty = 0
    sellable_batches = []
    has_short = False
    has_critical = False
    has_expired = False
    has_quarantined = False

    critical_cutoff = today + timedelta(days=product.tenant.critical_expiry_days)
    short_cutoff = today + timedelta(days=product.tenant.short_expiry_days)

    for b in batches:
        if b.quarantine:
            quarantined_qty += b.current_qty
            has_quarantined = True
        elif b.expiry_date < today:
            expired_qty += b.current_qty
            has_expired = True
        else:
            sellable_qty += b.current_qty
            sellable_batches.append(b)
            if b.expiry_date <= critical_cutoff:
                has_critical = True
            elif b.expiry_date <= short_cutoff:
                has_short = True

    primary_batch = sellable_batches[0] if sellable_batches else (batches[0] if batches else None)
    extra_batch_count = max(0, len(batches) - 1)
    unit = product.display_unit
    unit_ratio = f"{product.pack_display} / {unit}" if product.pack_display else f"1 {unit}"

    if product.total_qty == 0:
        status_key, status_label, status_class = "out_of_stock", "Out of Stock", "badge-red"
    elif sellable_qty == 0:
        if has_expired:
            status_key, status_label, status_class = "expired", "Expired", "badge-red"
        else:
            status_key, status_label, status_class = "quarantined", "Quarantined", "badge-blue"
    elif product.min_stock_level > 0 and sellable_qty < product.min_stock_level:
        status_key, status_label, status_class = "low_stock", "Low Stock", "badge-yellow"
    else:
        status_key, status_label, status_class = "in_stock", "In stock", "badge-green"

    sub_parts = []
    if sellable_qty != product.total_qty:
        sub_parts.append(f"{sellable_qty:,} sellable")
    if expired_qty:
        sub_parts.append(f"{expired_qty:,} expired")
    if quarantined_qty:
        sub_parts.append(f"{quarantined_qty:,} quarantined")
    if not sub_parts:
        if product.batch_count:
            sub_parts.append(f"{product.batch_count} batch{'es' if product.batch_count != 1 else ''}")
        else:
            sub_parts.append("No active stock")

    return {
        "product": product,
        "is_composite": False,
        "primary_batch": primary_batch,
        "extra_batch_count": extra_batch_count,
        "batch_count": product.batch_count,
        "sellable_qty": sellable_qty,
        "total_qty": product.total_qty,
        "unit": unit,
        "unit_ratio": unit_ratio,
        "available_display": f"{sellable_qty:,} {unit}",
        "stock_sub": " · ".join(sub_parts),
        "total_display": f"{product.total_qty:,} {unit}",
        "status_key": status_key,
        "status_label": status_label,
        "status_class": status_class,
        "has_active_batch": bool(sellable_batches),
        "has_short": has_short,
        "has_critical": has_critical,
        "has_expired": has_expired,
        "has_quarantined": has_quarantined,
        "is_low_stock": product.min_stock_level > 0 and sellable_qty < product.min_stock_level,
        "is_in_stock": sellable_qty > 0,
        "is_out_of_stock": product.total_qty == 0,
        "component_rows": [],
        "single_component": None,
        "linked_parent_id": None,
    }


def _build_composite_row(product, components, batches_by_product, today):
    component_rows = []
    available_pack_counts = []
    total_pack_counts = []
    has_active = False
    has_short = False
    has_critical = False
    has_expired = False
    has_quarantined = False

    critical_cutoff = today + timedelta(days=product.tenant.critical_expiry_days)
    short_cutoff = today + timedelta(days=product.tenant.short_expiry_days)

    for pc in components:
        comp = pc.component
        comp_batches = batches_by_product.get(comp.pk, [])
        c_sellable = 0
        c_total = 0
        c_sellable_batches = []
        for b in comp_batches:
            c_total += b.current_qty
            if b.quarantine:
                has_quarantined = True
            elif b.expiry_date < today:
                has_expired = True
            else:
                c_sellable += b.current_qty
                c_sellable_batches.append(b)
                has_active = True
                if b.expiry_date <= critical_cutoff:
                    has_critical = True
                elif b.expiry_date <= short_cutoff:
                    has_short = True

        packs_sellable = c_sellable // pc.quantity
        packs_total = c_total // pc.quantity
        available_pack_counts.append(packs_sellable)
        total_pack_counts.append(packs_total)
        component_rows.append({
            "component": comp,
            "quantity": pc.quantity,
            "sellable_qty": c_sellable,
            "total_qty": c_total,
            "packs_possible": packs_sellable,
            "primary_batch": c_sellable_batches[0] if c_sellable_batches else (comp_batches[0] if comp_batches else None),
        })

    available_packs = min(available_pack_counts) if available_pack_counts else 0
    total_packs = min(total_pack_counts) if total_pack_counts else 0
    unit = product.display_unit
    is_single = len(component_rows) == 1
    single_info = component_rows[0] if is_single else None

    if is_single:
        c = single_info["component"]
        c_qty = single_info["quantity"]
        c_unit = c.display_unit
        unit_ratio = f"{c_qty} {c_unit} / {unit}"
        primary_batch = single_info["primary_batch"]
        avail_units = available_packs * c_qty
        total_units = single_info["total_qty"]
        stock_sub = f"{avail_units:,} {c_unit} sellable"
        total_display = f"{total_units:,} {c_unit}"
        summary_label = f"Composite {unit} ({c_qty} × {c.name})"
        formula_sub = f"{c_qty}× {c.short_code or c.name}"
        linked_parent_id = c.pk
    else:
        unit_ratio = f"{len(component_rows)} components / {unit}"
        primary_batch = None
        stock_sub = f"from {len(component_rows)} component items" if component_rows else "No components configured"
        total_display = f"{available_packs:,} {unit}"
        summary_label = f"Composite {unit} ({len(component_rows)} component{'s' if len(component_rows) != 1 else ''})"
        formula_sub = ", ".join(f"{r['quantity']}× {r['component'].short_code or r['component'].name}" for r in component_rows[:2])
        if len(component_rows) > 2:
            formula_sub += f" +{len(component_rows) - 2}"
        linked_parent_id = None

    if total_packs == 0:
        status_key, status_label, status_class = "out_of_stock", "Out of Stock", "badge-red"
    elif available_packs == 0:
        if has_expired:
            status_key, status_label, status_class = "expired", "Expired", "badge-red"
        else:
            status_key, status_label, status_class = "quarantined", "Quarantined", "badge-blue"
    elif product.min_stock_level > 0 and available_packs < product.min_stock_level:
        status_key, status_label, status_class = "low_stock", "Low Stock", "badge-yellow"
    else:
        status_key, status_label, status_class = "in_stock", "In stock", "badge-green"

    return {
        "product": product,
        "is_composite": True,
        "primary_batch": primary_batch,
        "extra_batch_count": 0,
        "batch_count": 1 if primary_batch else 0,
        "sellable_qty": available_packs,
        "total_qty": total_packs,
        "unit": unit,
        "unit_ratio": unit_ratio,
        "available_display": f"{available_packs:,} {unit}",
        "stock_sub": stock_sub,
        "total_display": total_display,
        "status_key": status_key,
        "status_label": status_label,
        "status_class": status_class,
        "has_active_batch": has_active,
        "has_short": has_short,
        "has_critical": has_critical,
        "has_expired": has_expired,
        "has_quarantined": has_quarantined,
        "is_low_stock": product.min_stock_level > 0 and available_packs < product.min_stock_level,
        "is_in_stock": available_packs > 0,
        "is_out_of_stock": total_packs == 0,
        "component_rows": component_rows,
        "single_component": single_info,
        "is_single_component": is_single,
        "summary_label": summary_label,
        "formula_sub": formula_sub or "No components linked",
        "linked_parent_id": linked_parent_id,
    }


def _row_matches_filters(row, stock_filter, batch_status):
    if stock_filter == "in_stock" and not row["is_in_stock"]:
        return False
    if stock_filter == "low_stock" and not row["is_low_stock"]:
        return False
    if stock_filter == "out_of_stock" and not row["is_out_of_stock"]:
        return False

    if batch_status == "active" and not row["has_active_batch"]:
        return False
    if batch_status == "short" and not row["has_short"]:
        return False
    if batch_status == "critical" and not row["has_critical"]:
        return False
    if batch_status == "expired" and not row["has_expired"]:
        return False
    if batch_status == "quarantined" and not row["has_quarantined"]:
        return False
    return True


def _group_rows(rows):
    """Place single-component composites directly under their base item when both are present."""
    by_product = {r["product"].pk: r for r in rows}
    children_by_parent = {}
    top_level = []

    for row in rows:
        parent_id = row.get("linked_parent_id")
        if row["is_composite"] and parent_id and parent_id in by_product:
            children_by_parent.setdefault(parent_id, []).append(row)
        else:
            top_level.append(row)

    ordered = []
    for row in top_level:
        row["is_tree_child"] = False
        ordered.append(row)
        for child in children_by_parent.get(row["product"].pk, []):
            child["is_tree_child"] = True
            ordered.append(child)
    return ordered


VALID_BATCH_STATUSES = {"", "active", "short", "critical", "expired", "quarantined"}
VALID_STOCK_FILTERS = {"", "in_stock", "low_stock", "out_of_stock"}
SUGGEST_LIMIT = 8


def _filter_inventory_queryset(queryset, item_type, query):
    if item_type == "single":
        queryset = queryset.filter(is_composite=False)
    elif item_type == "composite":
        queryset = queryset.filter(is_composite=True)

    if query:
        queryset = queryset.filter(
            Q(name__icontains=query)
            | Q(short_code__icontains=query)
            | Q(manufacturer__name__icontains=query)
            | Q(manufacturer__short_code__icontains=query)
            | Q(batches__batch_number__icontains=query)
            | Q(components__component__name__icontains=query)
            | Q(components__component__short_code__icontains=query)
        ).distinct()
    return queryset


class InventorySuggestView(TenantRequiredMixin, View):
    def get(self, request):
        query = request.GET.get("q", "").strip()
        if not query:
            return JsonResponse({"results": []})

        item_type = request.GET.get("type", "").strip().lower()
        tenant_id = request.user.tenant_id

        qty_subquery = (
            Batch.objects.filter(
                tenant_id=tenant_id, product_id=OuterRef("pk"), current_qty__gt=0
            )
            .values("product_id")
            .annotate(total=Sum("current_qty"))
            .values("total")[:1]
        )

        qs = (
            Product.objects.select_related("manufacturer")
            .annotate(
                total_qty=Coalesce(Subquery(qty_subquery, output_field=IntegerField()), 0),
                _rank=Case(
                    When(short_code__iexact=query, then=0),
                    When(short_code__istartswith=query, then=1),
                    When(name__istartswith=query, then=2),
                    default=3,
                    output_field=IntegerField(),
                ),
            )
        )
        qs = _filter_inventory_queryset(qs, item_type, query)
        matches = list(qs.order_by("_rank", "name", "pk")[:SUGGEST_LIMIT])

        product_ids = [p.pk for p in matches]
        matched_batches = {}
        if product_ids:
            for b in (
                Batch.objects.filter(
                    tenant_id=tenant_id,
                    product_id__in=product_ids,
                    batch_number__icontains=query,
                    current_qty__gt=0,
                )
                .order_by("expiry_date", "batch_number")
                .values("product_id", "batch_number")
            ):
                matched_batches.setdefault(b["product_id"], b["batch_number"])

        results = [
            {
                "id": str(p.pk),
                "name": p.name,
                "short_code": p.short_code or "",
                "manufacturer": p.manufacturer.name if p.manufacturer_id else "",
                "is_composite": p.is_composite,
                "is_active": p.is_active,
                "unit": p.display_unit,
                "total_qty": p.total_qty,
                "matched_batch": matched_batches.get(p.pk, ""),
            }
            for p in matches
        ]
        return JsonResponse({"results": results})


class InventoryListView(TenantRequiredMixin, ListView):
    model = Product
    template_name = "nmed/inventory/product_list.html"
    context_object_name = "products"
    page_size = 50

    def get_queryset(self):
        tenant_id = self.request.user.tenant_id
        qty_subquery = (
            Batch.objects.filter(
                tenant_id=tenant_id, product_id=OuterRef("pk"), current_qty__gt=0
            )
            .values("product_id")
            .annotate(total=Sum("current_qty"))
            .values("total")[:1]
        )
        count_subquery = (
            Batch.objects.filter(
                tenant_id=tenant_id, product_id=OuterRef("pk"), current_qty__gt=0
            )
            .values("product_id")
            .annotate(cnt=Count("pk"))
            .values("cnt")[:1]
        )
        queryset = (
            super()
            .get_queryset()
            .select_related("tenant", "manufacturer")
            .annotate(
                total_qty=Coalesce(Subquery(qty_subquery, output_field=IntegerField()), 0),
                batch_count=Coalesce(Subquery(count_subquery, output_field=IntegerField()), 0),
            )
        )
        item_type = self.request.GET.get("type", "").strip().lower()
        query = self.request.GET.get("q", "").strip()
        queryset = _filter_inventory_queryset(queryset, item_type, query)
        return queryset.order_by("name", "pk")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        tenant = self.request.user.tenant
        products = list(context["products"])

        stock_filter = self.request.GET.get("stock", "").strip().lower()
        batch_status = self.request.GET.get("batch_status", "").strip().lower()
        item_type = self.request.GET.get("type", "").strip().lower()

        if stock_filter not in VALID_STOCK_FILTERS:
            raise SuspiciousOperation("Unknown stock filter.")
        if batch_status not in VALID_BATCH_STATUSES:
            raise SuspiciousOperation("Unknown expiry status.")

        composite_ids = [p.pk for p in products if p.is_composite]
        components_by_parent = {}
        if composite_ids:
            for pc in (
                ProductComponent.objects.filter(parent_id__in=composite_ids)
                .select_related("component__manufacturer", "component__tenant")
                .order_by("component__name", "pk")
            ):
                components_by_parent.setdefault(pc.parent_id, []).append(pc)

        product_ids = {p.pk for p in products if not p.is_composite}
        for pcs in components_by_parent.values():
            for pc in pcs:
                product_ids.add(pc.component_id)

        batches_by_product = {}
        if product_ids:
            all_batches = (
                Batch.objects.filter(product_id__in=product_ids, current_qty__gt=0)
                .select_related("tenant")
                .order_by("expiry_date", "created_at", "batch_number")
            )
            for b in all_batches:
                batches_by_product.setdefault(b.product_id, []).append(b)

        rows = []
        for p in products:
            if p.is_composite:
                row = _build_composite_row(p, components_by_parent.get(p.pk, []), batches_by_product, today)
            else:
                row = _build_standard_row(p, batches_by_product.get(p.pk, []), today)
            if _row_matches_filters(row, stock_filter, batch_status):
                rows.append(row)

        grouped_rows = _group_rows(rows)
        paginator = Paginator(grouped_rows, self.page_size)
        page_obj = paginator.get_page(self.request.GET.get("page"))
        context["stock_rows"] = page_obj.object_list
        context["paginator"] = paginator
        context["page_obj"] = page_obj
        context["is_paginated"] = page_obj.has_other_pages()
        if stock_filter or batch_status:
            matched_ids = [r["product"].pk for r in grouped_rows]
            context["products"] = context["products"].filter(pk__in=matched_ids)
        context["selected_type"] = item_type
        context["selected_stock"] = stock_filter
        context["selected_batch_status"] = batch_status
        context["has_filters"] = bool(
            self.request.GET.get("q", "").strip() or item_type or stock_filter or batch_status
        )
        context.update(_inventory_kpis(tenant, today))
        return context


class ProductBatchListView(TenantRequiredMixin, ListView):
    model = Batch
    template_name = "nmed/inventory/batch_list.html"
    context_object_name = "batches"

    @cached_property
    def product(self):
        return get_object_or_404(Product.objects.select_related("manufacturer"), pk=self.kwargs["pk"])

    def get_queryset(self):
        queryset = (
            super()
            .get_queryset()
            .select_related("tenant", "product", "product__manufacturer")
            .filter(product=self.product, current_qty__gt=0)
        )
        query = self.request.GET.get("q", "").strip()
        if query:
            queryset = queryset.filter(batch_number__icontains=query)
        status = self.request.GET.get("status", "")
        if status:
            today = timezone.localdate()
            tenant = self.request.user.tenant
            critical = today + timedelta(days=tenant.critical_expiry_days)
            short = today + timedelta(days=tenant.short_expiry_days)
            if status == "expired":
                queryset = queryset.filter(expiry_date__lt=today)
            elif status == "critical":
                queryset = queryset.filter(expiry_date__gte=today, expiry_date__lte=critical)
            elif status == "short":
                queryset = queryset.filter(expiry_date__gt=critical, expiry_date__lte=short)
            else:
                raise SuspiciousOperation("Unknown expiry status.")
        return queryset.order_by("expiry_date", "product__name", "batch_number")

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
    success_url = reverse_lazy("inventory_list")

    def get_initial(self):
        initial = super().get_initial()
        raw_product = self.request.GET.get("product", "").strip()
        if raw_product:
            try:
                product_id = UUID(raw_product)
            except ValueError:
                return initial
            product = Product.objects.filter(pk=product_id, is_active=True, is_composite=False).first()
            if product:
                initial["product"] = product.pk
        return initial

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

    def get_success_url(self):
        return reverse_lazy("inventory_product", args=[self.batch.product_id])

    @cached_property
    def batch(self):
        return get_object_or_404(Batch.objects.select_related("product"), pk=self.kwargs["pk"])

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["initial"] = {"sale_rate": self.batch.sale_rate}
        return kwargs

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            title=f"Sale rate: {self.batch.product.name} / {self.batch.batch_number}",
            return_url=self.get_success_url(),
            **kwargs,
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


class ReorderSuggestionsView(TenantRequiredMixin, View):
    template_name = "nmed/inventory/reorder.html"
    lookback_options = (15, 30, 60, 90)
    cover_options = (15, 30, 45, 60, 90)

    def get(self, request):
        raw_days = request.GET.get("days", "30").strip()
        raw_cover = request.GET.get("cover", "30").strip()
        if raw_days not in {str(d) for d in self.lookback_options}:
            raise SuspiciousOperation("Unknown lookback window.")
        if raw_cover not in {str(c) for c in self.cover_options}:
            raise SuspiciousOperation("Unknown stock cover window.")
        lookback_days = int(raw_days)
        cover_days = int(raw_cover)
        suggestions = reorder_suggestions(
            request.user.tenant_id,
            lookback_days=lookback_days,
            cover_days=cover_days,
        )
        return render(request, self.template_name, {
            "suggestions": suggestions,
            "lookback_days": lookback_days,
            "cover_days": cover_days,
            "lookback_options": self.lookback_options,
            "cover_options": self.cover_options,
            "critical_count": sum(1 for row in suggestions if row.urgency == "CRITICAL"),
            "total_suggested_units": sum(row.suggested_qty for row in suggestions),
        })
