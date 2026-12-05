from django.urls import path

from . import views

urlpatterns = [
    path("", views.ReportIndexView.as_view(), name="report_index"),
    path("stock.csv", views.StockValuationView.as_view(), name="stock_valuation"),
    path("sales.csv", views.SalesRegisterView.as_view(), name="sales_register"),
    path("sales-hsn.csv", views.HsnSummaryView.as_view(), name="sales_hsn_summary"),
    path("purchases.csv", views.PurchaseRegisterView.as_view(), name="purchase_register"),
    path("sales/<str:category>.csv", views.SalesGstSummaryView.as_view(), name="sales_gst_summary"),
    path("credit-notes.csv", views.CreditNoteRegisterView.as_view(), name="credit_note_register"),
    path("debit-notes.csv", views.DebitNoteRegisterView.as_view(), name="debit_note_register"),
    path("pnl/", views.PnlReportView.as_view(), name="pnl_report"),
    path("pnl.csv", views.PnlCsvView.as_view(), name="pnl_csv"),
    path("pnl.json", views.PnlJsonView.as_view(), name="pnl_json"),
]

