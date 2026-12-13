from django.db import transaction
from django.urls import reverse, reverse_lazy
from nsuite_core.master_views import MasterCreateView, MasterListView, MasterUpdateView

from .forms import PartyForm
from .models import Party


class PartyListView(MasterListView):
    model = Party
    ordering = ["name"]
    search_fields = ("name", "phone", "gstin")
    title = "Customers"
    create_url = "party_create"
    update_url = "party_update"

    def get_queryset(self):
        queryset = super().get_queryset()
        party_filter = self.request.GET.get("type")
        if party_filter == "supplier":
            types = (Party.PartyType.SUPPLIER, Party.PartyType.BOTH)
        else:
            types = (Party.PartyType.MEDICAL_SHOP, Party.PartyType.DOCTOR, Party.PartyType.BOTH)
        return queryset.filter(party_type__in=types)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        party_filter = "supplier" if self.request.GET.get("type") == "supplier" else "customer"
        context.update(
            title="Suppliers" if party_filter == "supplier" else "Customers",
            party_filter=party_filter,
            party_label=party_filter,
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
