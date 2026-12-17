from django.urls import path
from apps.payments.views import (
    PaymentInitiateView,
    PaymentVerifyView,
    PaymentCancelView,
    AdminLedgerListView,
)

app_name = 'payments'

urlpatterns = [
    path('initiate/', PaymentInitiateView.as_view(), name='initiate_payment'),
    path('verify/', PaymentVerifyView.as_view(), name='verify_payment'),
    path('cancel/', PaymentCancelView.as_view(), name='cancel_payment'),
    path('admin/ledger/', AdminLedgerListView.as_view(), name='admin_ledger_list'),
]

