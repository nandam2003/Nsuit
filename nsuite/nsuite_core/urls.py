"""nsuite_core URL patterns – dashboard, authentication, sign-up, password reset."""
from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.DashboardView.as_view(), name="dashboard"),
    path("login/", views.NMedLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("signup/", views.SignupView.as_view(), name="signup"),
    path("password-reset/", views.NMedPasswordResetView.as_view(), name="password_reset"),
    path("password-reset/done/", views.NMedPasswordResetDoneView.as_view(), name="password_reset_done"),
    path(
        "password-reset/confirm/<uidb64>/<token>/",
        views.NMedPasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        views.NMedPasswordResetCompleteView.as_view(),
        name="password_reset_complete",
    ),
    path("healthz/", views.healthz, name="healthz"),
    path("service-worker.js", views.ServiceWorkerView.as_view(), name="service_worker"),
]
