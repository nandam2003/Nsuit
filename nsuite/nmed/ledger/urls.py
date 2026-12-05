from django.urls import path

from . import views

urlpatterns = [
    path("vouchers/", views.VoucherListView.as_view(), name="voucher_list"),
    path("vouchers/new/", views.VoucherCreateView.as_view(), name="voucher_create"),
    path("outstanding/", views.OutstandingView.as_view(), name="outstanding"),
]

