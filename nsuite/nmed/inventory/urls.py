from django.urls import path

from . import views

urlpatterns = [
    path("products/", views.InventoryListView.as_view(), name="inventory_list"),
    path("products/suggest/", views.InventorySuggestView.as_view(), name="inventory_suggest"),
    path("reorder/", views.ReorderSuggestionsView.as_view(), name="reorder_suggestions"),
    path("products/<uuid:pk>/", views.ProductBatchListView.as_view(), name="inventory_product"),
    path("opening/", views.OpeningStockView.as_view(), name="opening_stock"),
    path("<uuid:pk>/sale-rate/", views.BatchSaleRateView.as_view(), name="batch_sale_rate"),
    path("quarantine/", views.QuarantinedStockListView.as_view(), name="quarantined_stock_list"),
    path("quarantine/<uuid:pk>/release/", views.QuarantinedStockReleaseView.as_view(), name="quarantine_release"),
    path("<uuid:pk>/expiry-return/", views.ExpiryReturnChoicesView.as_view(), name="expiry_return_choices"),
]

