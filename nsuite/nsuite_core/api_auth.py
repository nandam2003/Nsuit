from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from .context import set_current_tenant


class TenantJWTAuthentication(JWTAuthentication):
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        if not user.tenant_id:
            raise AuthenticationFailed("An agency must be assigned to your account.")
        set_current_tenant(str(user.tenant_id))
        return user, token
