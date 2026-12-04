from django.contrib import admin

from tutor_booking.admin import ReadOnlyModelAdmin

from .models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    Payout,
    TenantPaymentAccount,
)


@admin.register(TenantPaymentAccount)
class TenantPaymentAccountAdmin(ReadOnlyModelAdmin):
    list_display = ("id", "tenant", "provider", "ingestion_enabled", "created_at")
    list_filter = ("provider", "ingestion_enabled")
    search_fields = ("tenant__name", "provider")


@admin.register(PaymentAddress)
class PaymentAddressAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "tenant",
        "provider",
        "address",
        "status",
        "activates_at",
        "retired_at",
        "created_at",
    )
    list_filter = ("provider", "status")
    search_fields = ("address", "tenant__name")


@admin.register(Order)
class OrderAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "tenant",
        "student",
        "amount",
        "currency",
        "status",
        "idempotency_key",
        "txid_attempt_count",
        "claimed_at",
        "claimed_txhash",
        "claim_declined_at",
        "claim_declined_by",
        "claim_decline_reason",
        "created_at",
        "expires_at",
    )
    list_filter = ("status", "currency")
    search_fields = (
        "idempotency_key",
        "claimed_txhash",
        "claim_decline_reason",
        "claim_declined_by__username",
        "student__username",
        "tenant__name",
    )
    readonly_fields = (
        "claim_declined_at",
        "claim_declined_by",
        "claim_decline_reason",
    )


@admin.register(Payment)
class PaymentAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "external_id",
        "tenant",
        "order",
        "claimed_by",
        "provider",
        "txhash",
        "log_index",
        "gross_amount",
        "net_amount",
        "currency",
        "status",
        "reviewed_by",
        "reviewed_at",
        "created_at",
    )
    list_filter = ("status", "provider", "currency")
    search_fields = (
        "external_id",
        "txhash",
        "claimed_by__username",
        "tenant__name",
    )


@admin.register(BlockchainScanState)
class BlockchainScanStateAdmin(ReadOnlyModelAdmin):
    list_display = (
        "provider",
        "last_scanned_block",
        "last_scanned_block_time",
        "last_scanned_at",
        "locked_until",
        "consecutive_failures",
    )
    search_fields = ("provider", "last_error")
    readonly_fields = ("last_scanned_at",)


@admin.register(Payout)
class PayoutAdmin(ReadOnlyModelAdmin):
    list_display = (
        "id",
        "tenant",
        "student",
        "provider",
        "destination",
        "external_ref",
        "amount_net",
        "status",
        "created_at",
    )
    list_filter = ("status", "provider")
    search_fields = (
        "external_ref",
        "destination",
        "student__username",
        "tenant__name",
    )
