from django.urls import path

from . import views

urlpatterns = [
    path("agency/", views.TenantProfileView.as_view(), name="tenant_profile"),
]

