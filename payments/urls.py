from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.teacher_finance_dashboard, name="teacher_finance"),
    path("manual-topup/", views.manual_topup, name="manual_topup"),
    path(
        "claims/<int:order_id>/decline/",
        views.claim_decline,
        name="claim_decline",
    ),
    path(
        "payouts/<int:payout_id>/processing/",
        views.payout_mark_processing,
        name="payout_mark_processing",
    ),
    path(
        "payouts/<int:payout_id>/complete/",
        views.payout_complete,
        name="payout_complete",
    ),
    path(
        "payouts/<int:payout_id>/reject/",
        views.payout_reject,
        name="payout_reject",
    ),
    path(
        "disputes/<int:booking_id>/resolve/",
        views.dispute_resolve,
        name="dispute_resolve",
    ),
    path(
        "export-csv/",
        views.export_ledger_csv,
        name="export_ledger_csv",
    ),
    path(
        "receiving-address/",
        views.receiving_address_update,
        name="receiving_address_update",
    ),
    path(
        "crypto-review/<int:payment_id>/approve/",
        views.crypto_review_approve,
        name="crypto_review_approve",
    ),
    path(
        "crypto-review/<int:payment_id>/assign/",
        views.crypto_review_assign,
        name="crypto_review_assign",
    ),
    path(
        "crypto-review/<int:payment_id>/manual-credit/",
        views.crypto_review_manual_credit,
        name="crypto_review_manual_credit",
    ),
    path(
        "crypto-review/<int:payment_id>/reverify/",
        views.crypto_review_reverify,
        name="crypto_review_reverify",
    ),
    path(
        "crypto-review/<int:payment_id>/override/",
        views.crypto_review_override,
        name="crypto_review_override",
    ),
    path(
        "crypto-review/<int:payment_id>/reject/",
        views.crypto_review_reject,
        name="crypto_review_reject",
    ),
]
