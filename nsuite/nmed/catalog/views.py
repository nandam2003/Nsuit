from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.generic import CreateView, ListView, UpdateView
from nsuite_core.master_views import MasterCreateView, MasterListView, MasterUpdateView
from nsuite_core.permissions import AdminRequiredMixin, TenantRequiredMixin

from .forms import HsnCodeForm, ManufacturerForm, ProductComponentFormSet, ProductForm
from .models import HsnCode, Manufacturer, Product


class ManufacturerListView(TenantRequiredMixin, ListView):
    model = Manufacturer
    template_name = "nmed/catalog/manufacturer_list.html"
    context_object_name = "manufacturers"
    ordering = ["name", "short_code"]

    def get_queryset(self):
        queryset = super().get_queryset()
        search = self.request.GET.get("q", "").strip()
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(short_code__icontains=search))
        return queryset


class ManufacturerCreateView(AdminRequiredMixin, TenantRequiredMixin, CreateView):
    model = Manufacturer
    form_class = ManufacturerForm
    template_name = "nmed/catalog/manufacturer_form.html"
    success_url = reverse_lazy("manufacturer_list")

    def form_valid(self, form):
        form.instance.tenant_id = self.request.user.tenant_id
        return super().form_valid(form)


class ManufacturerUpdateView(AdminRequiredMixin, TenantRequiredMixin, UpdateView):
    model = Manufacturer
    form_class = ManufacturerForm
    template_name = "nmed/catalog/manufacturer_form.html"
    success_url = reverse_lazy("manufacturer_list")


class HsnListView(MasterListView):
    model = HsnCode
    ordering = ["code"]
    search_fields = ("code", "description")
    title = "Tax codes"
    create_url = "hsn_create"
    update_url = "hsn_update"


class HsnCreateView(MasterCreateView):
    model = HsnCode
    form_class = HsnCodeForm
    title = "Add tax code"
    success_url = reverse_lazy("hsn_list")


class HsnUpdateView(MasterUpdateView):
    model = HsnCode
    form_class = HsnCodeForm
    title = "Edit tax code"
    success_url = reverse_lazy("hsn_list")


class ProductListView(MasterListView):
    model = Product
    template_name = "nmed/catalog/product_list.html"
    ordering = ["name"]
    search_fields = ("name", "manufacturer__name", "manufacturer__short_code")
    title = "Medicines & products"
    create_url = "product_create"
    update_url = "product_update"

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .select_related("manufacturer", "hsn")
            .prefetch_related("components__component__manufacturer")
        )


class ProductCreateView(MasterCreateView):
    model = Product
    form_class = ProductForm
    template_name = "nmed/catalog/product_form.html"
    title = "Add medicine or product"
    success_url = reverse_lazy("product_list")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if "component_formset" not in context:
            context["component_formset"] = ProductComponentFormSet(prefix="components")
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        if form.is_valid():
            product = form.save(commit=False)
            product.tenant_id = request.user.tenant_id
            formset = ProductComponentFormSet(
                request.POST, instance=product, prefix="components",
                form_kwargs={"parent_product": product},
            )
            if not product.is_composite or formset.is_valid():
                product.save()
                if product.is_composite:
                    for comp in formset.save(commit=False):
                        comp.tenant_id = request.user.tenant_id
                        comp.parent = product
                        comp.save()
                    for deleted in formset.deleted_objects:
                        deleted.delete()
                return redirect(self.success_url)
        else:
            formset = ProductComponentFormSet(request.POST, prefix="components")
        return render(
            request,
            self.template_name,
            self.get_context_data(form=form, component_formset=formset),
        )


class ProductUpdateView(MasterUpdateView):
    model = Product
    form_class = ProductForm
    template_name = "nmed/catalog/product_form.html"
    title = "Edit medicine or product"
    success_url = reverse_lazy("product_list")

    def get_queryset(self):
        queryset = super().get_queryset()
        return queryset.select_for_update() if self.request.method == "POST" else queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if "component_formset" not in context:
            context["component_formset"] = ProductComponentFormSet(
                instance=self.object,
                prefix="components",
                form_kwargs={"parent_product": self.object},
            )
        return context

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()
        formset = ProductComponentFormSet(
            request.POST,
            instance=self.object,
            prefix="components",
            form_kwargs={"parent_product": self.object},
        )
        if form.is_valid():
            product = form.save(commit=False)
            if not product.is_composite or formset.is_valid():
                product.save()
                if product.is_composite:
                    for comp in formset.save(commit=False):
                        comp.tenant_id = request.user.tenant_id
                        comp.parent = product
                        comp.save()
                    for deleted in formset.deleted_objects:
                        deleted.delete()
                else:
                    product.components.all().delete()
                return redirect(self.success_url)
        return render(
            request,
            self.template_name,
            self.get_context_data(form=form, component_formset=formset),
        )

