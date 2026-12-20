"""Cache-backed rate limiting for HTML auth views and JWT token endpoints."""
from hashlib import sha256

from django.conf import settings
from django.core.cache import cache
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

DEFAULT_AUTH_RATE_LIMITS = {
    "login": (10, 60),
    "signup": (5, 300),
    "password_reset": (5, 300),
    "password_reset_confirm": (10, 300),
}


def _client_ip(request) -> str:
    return (request.META.get("REMOTE_ADDR") or "unknown").strip()


def _rate_limit_key(scope: str, request) -> str:
    digest = sha256(f"{scope}:{_client_ip(request)}".encode()).hexdigest()
    return f"ratelimit:{scope}:{digest}"


def _consume_slot(scope: str, request, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Increment the counter for (scope, client IP) and return (allowed, retry_after_seconds)."""
    key = _rate_limit_key(scope, request)
    if cache.add(key, 1, timeout=window_seconds):
        return True, 0
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds)
        count = 1
    if count > limit:
        return False, window_seconds
    return True, 0


class RateLimitMixin:
    """Rate-limit POST submissions on Django auth views using the configured cache."""

    rate_limit_scope: str = ""

    def get_rate_limit(self) -> tuple[int, int]:
        configured = getattr(settings, "AUTH_RATE_LIMITS", DEFAULT_AUTH_RATE_LIMITS)
        return configured.get(
            self.rate_limit_scope,
            DEFAULT_AUTH_RATE_LIMITS.get(self.rate_limit_scope, (10, 60)),
        )

    def post(self, request, *args, **kwargs):
        if self.rate_limit_scope:
            limit, window = self.get_rate_limit()
            allowed, retry_after = _consume_slot(self.rate_limit_scope, request, limit, window)
            if not allowed:
                form = self.get_form()
                form.add_error(
                    None,
                    "Too many attempts. Please wait a few minutes and try again.",
                )
                response = self.render_to_response(
                    self.get_context_data(form=form, rate_limited=True),
                    status=429,
                )
                response["Retry-After"] = str(retry_after)
                return response
        return super().post(request, *args, **kwargs)


class ThrottledTokenObtainPairView(TokenObtainPairView):
    throttle_scope = "token"


class ThrottledTokenRefreshView(TokenRefreshView):
    throttle_scope = "token_refresh"
