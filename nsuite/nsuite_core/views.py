"""nsuite_core views – Dashboard and core pages."""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView
from nmed.inventory.alerts import expiry_counts


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = "core/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = self.request.user.tenant
        if tenant is None:
            return ctx
        counts = expiry_counts(tenant)
        ctx["expired_count"] = counts.expired
        ctx["critical_count"] = counts.critical
        ctx["short_count"] = counts.short
        ctx["low_stock_count"] = counts.low_stock
        return ctx


class ServiceWorkerView(TemplateView):
    template_name = "core/service-worker.js"
    content_type = "application/javascript"

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response["Cache-Control"] = "no-cache"
        return response
