"""NSuit URL configuration."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("nsuite_core.urls")),
    path("", include("nmed.tenants.urls")),
    path("parties/", include("nmed.parties.urls")),
    path("catalog/", include("nmed.catalog.urls")),
    path("inventory/", include("nmed.inventory.urls")),
    path("purchase/", include("nmed.purchasing.urls")),
    path("billing/", include("nmed.billing.urls")),
    path("ledger/", include("nmed.ledger.urls")),
    path("reports/", include("nmed.reports.urls")),
    # DRF API
    path("api/", include("config.api_urls")),
]

if settings.DEBUG:
    import debug_toolbar
    urlpatterns = [path("__debug__/", include(debug_toolbar.urls))] + urlpatterns
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
