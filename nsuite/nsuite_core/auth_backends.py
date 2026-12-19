"""Authentication backend allowing sign-in with either email or username."""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailOrUsernameBackend(ModelBackend):
    """
    Authenticate against case-insensitive email first, then username.

    Preserves compatibility with legacy username-based accounts, Django admin,
    and DRF JWT token endpoints while allowing SaaS users to sign in by email.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        identifier = username if username is not None else kwargs.get(user_model.USERNAME_FIELD)
        if not identifier or password is None:
            return None

        identifier = str(identifier).strip()
        if not identifier:
            return None

        user = None
        if "@" in identifier:
            user = user_model.objects.filter(email__iexact=identifier).first()

        if user is None:
            try:
                user = user_model.objects.get(**{user_model.USERNAME_FIELD: identifier})
            except user_model.DoesNotExist:
                # Run password hasher once to mitigate timing-based user enumeration.
                user_model().set_password(password)
                return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
