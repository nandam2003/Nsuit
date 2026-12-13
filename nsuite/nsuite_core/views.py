"""nsuite_core views – Dashboard and core pages."""
from datetime import timedelta

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import SuspiciousOperation
from django.utils import timezone
from django.views.generic import TemplateView
from nmed.inventory.alerts import expiry_counts
from nmed.inventory.models import Batch


class DashboardView(LoginRequiredMixin, TemplateView):
    template_name = "core/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tenant = self.request.user.tenant
        if tenant is None:
            return ctx
        expiry_day_options = (15, 30, 45, 60, 90)
        selected_days = self.request.GET.get("expiry_days", "30")
        if selected_days not in {str(days) for days in expiry_day_options}:
            raise SuspiciousOperation("Unknown expiry window.")
        selected_days = int(selected_days)
        today = timezone.localdate()
        ctx["expiry_day_options"] = expiry_day_options
        ctx["selected_expiry_days"] = selected_days
        ctx["expiring_batches"] = Batch.objects.filter(
            current_qty__gt=0,
            expiry_date__gte=today,
            expiry_date__lte=today + timedelta(days=selected_days),
        ).select_related("product").order_by("expiry_date", "product__name", "batch_number", "pk")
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
