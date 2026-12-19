"""Authentication, sign-up, and password reset forms for NMed."""
import re
import uuid

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
)
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

User = get_user_model()


def generate_unique_username(email: str) -> str:
    """Derive a unique internal Django username from an email address."""
    local_part = email.split("@", 1)[0].lower()
    cleaned = re.sub(r"[^a-z0-9._-]", "", local_part)[:110] or "user"
    candidate = cleaned
    if not User.objects.filter(username__iexact=candidate).exists():
        return candidate
    for _ in range(10):
        suffix = uuid.uuid4().hex[:8]
        candidate = f"{cleaned[:141]}-{suffix}"
        if not User.objects.filter(username__iexact=candidate).exists():
            return candidate
    return f"user-{uuid.uuid4().hex[:16]}"


class EmailOrUsernameAuthenticationForm(AuthenticationForm):
    """Login form that accepts either email address or legacy username."""

    username = forms.CharField(
        label="Email or username",
        max_length=254,
        widget=forms.TextInput(
            attrs={
                "autofocus": True,
                "autocomplete": "username",
                "placeholder": "you@agency.com",
            }
        ),
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "current-password",
                "placeholder": "Enter your password",
            }
        ),
    )

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Your email/username or password was not accepted. Please try again.",
    }

    def clean_username(self):
        return self.cleaned_data["username"].strip()


class SignupForm(forms.Form):
    """Self-service sign-up creating one user (ADMIN) and one agency."""

    full_name = forms.CharField(
        label="Full name",
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "autofocus": True,
                "autocomplete": "name",
                "placeholder": "e.g., Arjun Rao",
            }
        ),
    )
    organization_name = forms.CharField(
        label="Agency / organization name",
        max_length=200,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "organization",
                "placeholder": "e.g., Sri Sai Pharma Distributors",
            }
        ),
    )
    email = forms.EmailField(
        label="Work email",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "autocomplete": "email",
                "placeholder": "you@agency.com",
            }
        ),
    )
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": "At least 8 characters",
            }
        ),
    )
    password2 = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": "Re-enter your password",
            }
        ),
    )

    def clean_full_name(self):
        value = " ".join(self.cleaned_data["full_name"].split())
        if not value:
            raise ValidationError("Enter your full name.")
        return value

    def clean_organization_name(self):
        value = " ".join(self.cleaned_data["organization_name"].split())
        if not value:
            raise ValidationError("Enter your agency or organization name.")
        return value

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email already exists. Try signing in instead.")
        return email

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "The two password fields didn't match.")
        elif password1:
            first_name, _, last_name = cleaned.get("full_name", "").partition(" ")
            candidate_user = User(
                email=cleaned.get("email", ""),
                first_name=first_name,
                last_name=last_name,
            )
            try:
                validate_password(password1, user=candidate_user)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class NMedPasswordResetForm(PasswordResetForm):
    """Styled password reset request form with normalized email lookup."""

    email = forms.EmailField(
        label="Email address",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "autofocus": True,
                "autocomplete": "email",
                "placeholder": "you@agency.com",
            }
        ),
    )

    def get_users(self, email):
        return super().get_users(email.strip().lower())


class NMedSetPasswordForm(SetPasswordForm):
    """Styled password reset confirmation form."""

    new_password1 = forms.CharField(
        label="New password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autofocus": True,
                "autocomplete": "new-password",
                "placeholder": "At least 8 characters",
            }
        ),
    )
    new_password2 = forms.CharField(
        label="Confirm new password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "new-password",
                "placeholder": "Re-enter your new password",
            }
        ),
    )
