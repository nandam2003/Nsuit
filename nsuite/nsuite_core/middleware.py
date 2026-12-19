"""
nsuite_core.middleware – Tenant context middleware.

Extracts the authenticated user's tenant_id and stores it in a
contextvars.ContextVar so TenantManager can scope all ORM queries.
"""
from django.utils.cache import patch_cache_control

from .context import clear_tenant_context, set_current_tenant


class TenantContextMiddleware:
    """
    Sets the current tenant context from the authenticated request user.
    Must come AFTER AuthenticationMiddleware in MIDDLEWARE list.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Set tenant context before the view
        tenant_id = None
        if hasattr(request, "user") and request.user.is_authenticated:
            if request.user.tenant_id:
                tenant_id = str(request.user.tenant_id)
        set_current_tenant(tenant_id)

        try:
            response = self.get_response(request)
            is_auth_route = request.path in (
                "/login/",
                "/signup/",
                "/api/token/",
                "/api/token/refresh/",
            ) or request.path.startswith("/password-reset/")
            if (hasattr(request, "user") and request.user.is_authenticated) or is_auth_route:
                patch_cache_control(response, private=True, no_store=True)
            return response
        finally:
            clear_tenant_context()
