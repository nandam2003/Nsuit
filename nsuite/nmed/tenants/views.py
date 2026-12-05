from django.db import transaction
from django.urls import reverse_lazy
from django.views.generic import UpdateView
from nsuite_core.permissions import AdminRequiredMixin, TenantRequiredMixin

from .forms import TenantProfileForm
from .models import Tenant


class TenantProfileView(AdminRequiredMixin, TenantRequiredMixin, UpdateView):
    model = Tenant
    form_class = TenantProfileForm
    template_name = "core/master_form.html"
    success_url = reverse_lazy("dashboard")

    def get_object(self, queryset=None):
        if self.request.method == "POST":
            return Tenant.objects.select_for_update().get(pk=self.request.user.tenant_id)
        return self.request.user.tenant

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(title="Organization profile", **kwargs)
