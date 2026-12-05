"""
nsuite_core.permissions – Role-based access control mixins and decorators.
"""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied


class RoleRequiredMixin(LoginRequiredMixin):
    """
    Mixin that restricts view access to users with specific roles.
    Usage:
        class MyView(RoleRequiredMixin, View):
            required_roles = ["ADMIN", "BILLING"]
    """
    required_roles: list[str] = []

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if (
            not request.user.is_superuser
            and self.required_roles
            and request.user.role not in self.required_roles
        ):
            raise PermissionDenied("You do not have permission to access this page.")
        return super().dispatch(request, *args, **kwargs)


class TenantRequiredMixin(LoginRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.tenant_id:
            raise PermissionDenied("An agency must be assigned to your account.")
        return super().dispatch(request, *args, **kwargs)


class AdminRequiredMixin(RoleRequiredMixin):
    required_roles = ["ADMIN"]


class BillingRequiredMixin(RoleRequiredMixin):
    required_roles = ["ADMIN", "BILLING"]


class AccountantRequiredMixin(RoleRequiredMixin):
    required_roles = ["ADMIN", "ACCOUNTANT"]
