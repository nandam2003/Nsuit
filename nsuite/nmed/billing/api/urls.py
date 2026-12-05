from django.urls import path
from nsuite_core.api import (
    BatchListAPI,
    PartyListAPI,
    ProductListAPI,
    PurchaseDetailAPI,
    PurchaseListCreateAPI,
    PurchaseReturnListCreateAPI,
    SalesDetailAPI,
    SalesListCreateAPI,
    SalesReturnListCreateAPI,
    VoucherListCreateAPI,
)

urlpatterns = [
    path("products/", ProductListAPI.as_view(), name="api_products"),
    path("batches/", BatchListAPI.as_view(), name="api_batches"),
    path("parties/", PartyListAPI.as_view(), name="api_parties"),
    path("sales/", SalesListCreateAPI.as_view(), name="api_sales"),
    path("sales/<uuid:pk>/", SalesDetailAPI.as_view(), name="api_sale_detail"),
    path("purchases/", PurchaseListCreateAPI.as_view(), name="api_purchases"),
    path("purchases/<uuid:pk>/", PurchaseDetailAPI.as_view(), name="api_purchase_detail"),
    path("sales-returns/", SalesReturnListCreateAPI.as_view(), name="api_sales_returns"),
    path("purchase-returns/", PurchaseReturnListCreateAPI.as_view(), name="api_purchase_returns"),
    path("vouchers/", VoucherListCreateAPI.as_view(), name="api_vouchers"),
]

