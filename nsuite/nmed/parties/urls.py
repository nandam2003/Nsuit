from django.urls import path

from . import views

urlpatterns = [
    path("", views.PartyListView.as_view(), name="party_list"),
    path("new/", views.PartyCreateView.as_view(), name="party_create"),
    path("<uuid:pk>/", views.CustomerOverviewView.as_view(), name="customer_overview"),
    path("<uuid:pk>/edit/", views.PartyUpdateView.as_view(), name="party_update"),
]

