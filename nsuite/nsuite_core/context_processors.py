"""
nsuite_core.context_processors – Template context processors.
"""


def tenant_context(request):
    """Inject tenant info into every template context."""
    tenant = None
    if hasattr(request, "user") and request.user.is_authenticated and request.user.tenant:
        tenant = request.user.tenant
    return {
        "current_tenant": tenant,
        "user_role": getattr(request.user, "role", None) if request.user.is_authenticated else None,
    }
