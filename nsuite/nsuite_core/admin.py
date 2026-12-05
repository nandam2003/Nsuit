from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ["username", "email", "tenant", "role", "is_active", "is_staff"]
    list_filter = ["role", "is_active", "is_staff", "tenant"]
    fieldsets = BaseUserAdmin.fieldsets + (
        ("NMed Organization", {"fields": ("tenant", "role")}),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("NMed Organization", {"fields": ("tenant", "role")}),
    )

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
