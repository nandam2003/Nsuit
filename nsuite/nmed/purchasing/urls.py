from django.urls import path

from . import views

urlpatterns = [
    path("", views.PurchaseListView.as_view(), name="purchase_list"),
    path("new/", views.PurchaseCreateView.as_view(), name="purchase_create"),
    path("returns/", views.PurchaseReturnListView.as_view(), name="purchase_return_list"),
    path("returns/<uuid:pk>/", views.PurchaseReturnDetailView.as_view(), name="purchase_return_detail"),
    path("returns/<uuid:pk>/print/", views.PurchaseReturnPrintView.as_view(), name="purchase_return_print"),
    path("returns/<uuid:pk>/pdf/", views.PurchaseReturnPdfView.as_view(), name="purchase_return_pdf"),
    path("expiry/<uuid:batch_pk>/new/", views.UnlinkedExpiryReturnView.as_view(), name="unlinked_expiry_return"),
    path("<uuid:pk>/", views.PurchaseDetailView.as_view(), name="purchase_detail"),
    path("<uuid:invoice_pk>/return/", views.PurchaseReturnCreateView.as_view(), name="purchase_return_create"),
]

