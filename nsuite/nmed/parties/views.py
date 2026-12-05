from django.db import transaction
from django.urls import reverse_lazy
from nsuite_core.master_views import MasterCreateView, MasterListView, MasterUpdateView

from .forms import PartyForm
from .models import Party


class PartyListView(MasterListView):
    model = Party
    ordering = ["name"]
    search_fields = ("name", "phone", "gstin")
    title = "Customers & suppliers"
    create_url = "party_create"
    update_url = "party_update"


class PartyCreateView(MasterCreateView):
    model = Party
    form_class = PartyForm
    title = "Add customer or supplier"
    success_url = reverse_lazy("party_list")


class PartyUpdateView(MasterUpdateView):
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
