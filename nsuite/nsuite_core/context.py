"""
nsuite_core.context – Thread-safe tenant context using Python contextvars.

Usage:
    set_current_tenant(tenant_id)   ← set by TenantContextMiddleware
    get_current_tenant_id()         ← read by TenantManager
    clear_tenant_context()          ← called on request teardown
"""
import contextvars

_tenant_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_tenant_id", default=None
)


def set_current_tenant(tenant_id: str | None) -> None:
    _tenant_id_var.set(tenant_id)


def get_current_tenant_id() -> str | None:
    return _tenant_id_var.get()


def clear_tenant_context() -> None:
    _tenant_id_var.set(None)
