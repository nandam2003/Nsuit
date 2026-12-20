"""nsuite_core views – Dashboard and core pages."""
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import SuspiciousOperation
from django.db import IntegrityError, transaction
from django.http import JsonResponse, QueryDict
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import FormView, TemplateView
from nmed.inventory.alerts import expiry_counts
from nmed.inventory.models import Batch
from nmed.reports.pnl_service import expenses_for_range, pnl_for_range
from nmed.reports.views import _pnl_range
from nmed.tenants.models import Tenant

from .forms import (
    EmailOrUsernameAuthenticationForm,
    NMedPasswordResetForm,
    NMedSetPasswordForm,
    SignupForm,
    generate_unique_username,
)
from .models import User
from .throttles import RateLimitMixin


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
        if self.request.user.can_manage_payments or self.request.user.is_superuser:
            period, start, end = _pnl_range(QueryDict("period=6m"), default="6m")
            ctx["insight_period"] = period
            ctx["insight_start"] = start
            ctx["insight_end"] = end
            ctx["pnl_summary"] = pnl_for_range(tenant.pk, start, end)
            ctx["expense_summary"] = expenses_for_range(tenant.pk, start, end)
        return ctx


class NMedLoginView(RateLimitMixin, auth_views.LoginView):
    template_name = "core/login.html"
    authentication_form = EmailOrUsernameAuthenticationForm
    redirect_authenticated_user = True
    rate_limit_scope = "login"


class SignupView(RateLimitMixin, FormView):
    """Self-service account and agency sign-up (1 user = 1 agency for Phase 1)."""

    template_name = "core/signup.html"
    form_class = SignupForm
    success_url = reverse_lazy("dashboard")
    rate_limit_scope = "signup"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("dashboard")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        full_name = form.cleaned_data["full_name"]
        first_name, _, last_name = full_name.partition(" ")
        email = form.cleaned_data["email"]
        organization_name = form.cleaned_data["organization_name"]
        password = form.cleaned_data["password1"]

        try:
            with transaction.atomic():
                tenant = Tenant.objects.create(name=organization_name)
                user = User.objects.create_user(
                    username=generate_unique_username(email),
                    email=email,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                    tenant=tenant,
                    role=User.Role.ADMIN,
                    is_staff=False,
                    is_superuser=False,
                )
        except IntegrityError:
            form.add_error("email", "An account with this email already exists. Try signing in instead.")
            return self.form_invalid(form)

        auth_login(self.request, user, backend="nsuite_core.auth_backends.EmailOrUsernameBackend")
        messages.success(
            self.request,
            f"Welcome to NMed! Your organization “{tenant.name}” has been created.",
        )
        return super().form_valid(form)


class NMedPasswordResetView(RateLimitMixin, auth_views.PasswordResetView):
    template_name = "core/password_reset.html"
    form_class = NMedPasswordResetForm
    email_template_name = "core/emails/password_reset_email.txt"
    subject_template_name = "core/emails/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")
    rate_limit_scope = "password_reset"


class NMedPasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "core/password_reset_done.html"


class NMedPasswordResetConfirmView(RateLimitMixin, auth_views.PasswordResetConfirmView):
    template_name = "core/password_reset_confirm.html"
    form_class = NMedSetPasswordForm
    success_url = reverse_lazy("password_reset_complete")
    rate_limit_scope = "password_reset_confirm"


class NMedPasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "core/password_reset_complete.html"


class ServiceWorkerView(TemplateView):
    template_name = "core/service-worker.js"
    content_type = "application/javascript"

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response["Cache-Control"] = "no-cache"
        return response


def healthz(request):
    """Lightweight liveness check (avoids DB queries so serverless Postgres can scale to zero)."""
    response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    return response
