from django.urls import path

from . import views

urlpatterns = [
    path("manufacturers/", views.ManufacturerListView.as_view(), name="manufacturer_list"),
    path("manufacturers/new/", views.ManufacturerCreateView.as_view(), name="manufacturer_create"),
    path(
        "manufacturers/<uuid:pk>/edit/",
        views.ManufacturerUpdateView.as_view(),
        name="manufacturer_update",
    ),
    path("hsn/", views.HsnListView.as_view(), name="hsn_list"),
    path("hsn/new/", views.HsnCreateView.as_view(), name="hsn_create"),
    path("hsn/<uuid:pk>/edit/", views.HsnUpdateView.as_view(), name="hsn_update"),
    path("products/", views.ProductListView.as_view(), name="product_list"),
    path("products/new/", views.ProductCreateView.as_view(), name="product_create"),
    path("products/<uuid:pk>/edit/", views.ProductUpdateView.as_view(), name="product_update"),
]

