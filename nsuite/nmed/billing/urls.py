from django.urls import path

from . import views

urlpatterns = [
    path("", views.SalesListView.as_view(), name="sales_list"),
    path("new/", views.SalesCreateView.as_view(), name="sales_create"),
    path("preview/", views.SalesPreviewView.as_view(), name="sales_preview"),
    path("returns/", views.SalesReturnListView.as_view(), name="sales_return_list"),
    path("returns/<uuid:pk>/", views.SalesReturnDetailView.as_view(), name="sales_return_detail"),
    path("returns/<uuid:pk>/print/", views.SalesReturnPrintView.as_view(), name="sales_return_print"),
    path("returns/<uuid:pk>/pdf/", views.SalesReturnPdfView.as_view(), name="sales_return_pdf"),
    path("<uuid:pk>/", views.SalesDetailView.as_view(), name="sales_detail"),
    path("<uuid:pk>/pay/", views.SalesPaymentCreateView.as_view(), name="sales_record_payment"),
    path("<uuid:invoice_pk>/return/", views.SalesReturnCreateView.as_view(), name="sales_return_create"),
    path("<uuid:pk>/print/", views.SalesPrintView.as_view(), name="sales_print"),
    path("<uuid:pk>/pdf/", views.SalesPdfView.as_view(), name="sales_pdf"),
]

