from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class TenantPaymentAccount(models.Model):
    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="payment_accounts",
    )
    provider = models.CharField(max_length=32)
    ingestion_enabled = models.BooleanField(default=False)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "provider"],
                name="unique_tenant_provider_account",
            ),
        ]

    def __str__(self):
        return f"TenantPaymentAccount({self.tenant_id}, provider={self.provider})"


class PaymentAddress(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        PENDING_ACTIVATION = "PENDING_ACTIVATION", "Pending Activation"
        RETIRED = "RETIRED", "Retired"

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="payment_addresses",
    )
    provider = models.CharField(max_length=32)
    address = models.CharField(max_length=128, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    activates_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "address"],
                name="unique_provider_address",
            ),
            models.UniqueConstraint(
                fields=["tenant", "provider"],
                condition=models.Q(status="ACTIVE"),
                name="unique_active_tenant_provider_address",
            ),
        ]

    def __str__(self):
        return f"PaymentAddress({self.provider}: {self.address} [{self.status}])"


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETED = "COMPLETED", "Completed"
        EXPIRED = "EXPIRED", "Expired"
        CANCELLED = "CANCELLED", "Cancelled"
        REJECTED = "REJECTED", "Rejected"

    class Purpose(models.TextChoices):
        WALLET_TOPUP = "WALLET_TOPUP", "Wallet Top-Up"
        PACKAGE_CHECKOUT = "PACKAGE_CHECKOUT", "Package Checkout"
        SINGLE_LESSON_TOPUP = "SINGLE_LESSON_TOPUP", "Single-Lesson Checkout"

    ALLOWED_SINGLE_LESSON_OPTIONS = ("trial", "regular_25", "regular_50")

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="orders",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    order_purpose = models.CharField(
        max_length=24,
        choices=Purpose.choices,
        default=Purpose.WALLET_TOPUP,
    )
    target_offer = models.ForeignKey(
        "packages.PackageOffer",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="checkout_orders",
    )
    target_lesson_option = models.CharField(max_length=20, blank=True, default="")
    locked_checkout_snapshot = models.JSONField(default=dict, blank=True)
    payment_instructions_snapshot = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)

    # Student claim fields
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_txhash = models.CharField(max_length=128, blank=True)
    claimed_paid_at = models.DateTimeField(null=True, blank=True)
    txid_attempt_count = models.PositiveIntegerField(default=0)

    # Claim decline audit fields
    claim_declined_at = models.DateTimeField(null=True, blank=True)
    claim_declined_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="declined_order_claims",
    )
    claim_decline_reason = models.CharField(max_length=200, blank=True, default="")

    def clean(self):
        super().clean()
        if self.order_purpose == self.Purpose.PACKAGE_CHECKOUT:
            if not self.target_offer_id:
                raise ValidationError(
                    {
                        "target_offer": (
                            "A target package offer is required for package checkout orders."
                        )
                    }
                )
            if self.tenant_id and self.target_offer.tenant_id != self.tenant_id:
                raise ValidationError(
                    {"target_offer": "Target offer must belong to the order's tenant."}
                )
            if self.target_lesson_option:
                raise ValidationError(
                    {
                        "target_lesson_option": (
                            "Lesson option must be empty for package checkout orders."
                        )
                    }
                )
        elif self.order_purpose == self.Purpose.SINGLE_LESSON_TOPUP:
            if self.target_lesson_option not in self.ALLOWED_SINGLE_LESSON_OPTIONS:
                raise ValidationError(
                    {
                        "target_lesson_option": (
                            "Single-lesson checkout requires a valid lesson option."
                        )
                    }
                )
            if self.target_offer_id:
                raise ValidationError(
                    {
                        "target_offer": (
                            "Target offer must be empty for single-lesson checkout orders."
                        )
                    }
                )
        elif self.order_purpose == self.Purpose.WALLET_TOPUP:
            if self.target_offer_id:
                raise ValidationError(
                    {
                        "target_offer": (
                            "Target offer must be empty for wallet top-up orders."
                        )
                    }
                )
            if self.target_lesson_option:
                raise ValidationError(
                    {
                        "target_lesson_option": (
                            "Lesson option must be empty for wallet top-up orders."
                        )
                    }
                )

        if self.pk is None and self.amount is not None and self.tenant_id:
            if self.order_purpose in (
                self.Purpose.PACKAGE_CHECKOUT,
                self.Purpose.SINGLE_LESSON_TOPUP,
            ):
                dust_threshold = Decimal(
                    str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00")))
                ).quantize(Decimal("0.01"))
                if self.amount < dust_threshold:
                    raise ValidationError(
                        {
                            "amount": (
                                f"Amount must be at least {dust_threshold} {self.currency}."
                            )
                        }
                    )
            elif self.amount < self.tenant.min_topup_amount:
                raise ValidationError(
                    {
                        "amount": (
                            f"Amount must be at least {self.tenant.min_topup_amount} {self.currency}."
                        )
                    }
                )

    def __str__(self):
        return f"Order({self.id}, student={self.student_id}, amount={self.amount} {self.currency}, status={self.status})"


class Payment(models.Model):
    class Status(models.TextChoices):
        INITIATED = "INITIATED", "Initiated"
        PENDING_VERIFICATION = "PENDING_VERIFICATION", "Pending Verification"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        NEEDS_REVIEW = "NEEDS_REVIEW", "Needs Review"
        REJECTED = "REJECTED", "Rejected"

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="payments",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    claimed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    provider = models.CharField(max_length=32, default="manual")
    external_id = models.CharField(max_length=255, unique=True, db_index=True)
    txhash = models.CharField(max_length=66, null=True, blank=True, db_index=True)
    log_index = models.PositiveIntegerField(null=True, blank=True)
    gross_amount = models.DecimalField(max_digits=12, decimal_places=2)
    fee_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    net_amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="USD")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.INITIATED,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_payments",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    raw_metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "txhash"],
                condition=(
                    models.Q(txhash__isnull=False, log_index__isnull=True)
                    & ~models.Q(status="FAILED")
                ),
                name="unique_payment_active_txhash_pending",
            ),
            models.UniqueConstraint(
                fields=["provider", "txhash", "log_index"],
                condition=(
                    models.Q(txhash__isnull=False, log_index__isnull=False)
                    & ~models.Q(status="FAILED")
                ),
                name="unique_payment_active_txhash_log_index",
            ),
        ]

    def _normalize_txhash(self) -> None:
        if self.txhash is not None:
            cleaned = self.txhash.strip().lower()
            self.txhash = cleaned or None

    def clean(self):
        super().clean()
        self._normalize_txhash()

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is None or "txhash" in update_fields:
            self._normalize_txhash()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Payment({self.external_id}, gross={self.gross_amount} {self.currency}, status={self.status})"


class BlockchainScanState(models.Model):
    provider = models.CharField(max_length=32, primary_key=True)
    last_scanned_block = models.BigIntegerField(default=0)
    last_scanned_block_time = models.DateTimeField(null=True, blank=True)
    last_scanned_at = models.DateTimeField(auto_now=True)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    consecutive_failures = models.PositiveIntegerField(default=0)

    def __str__(self):
        return (
            f"BlockchainScanState({self.provider}, "
            f"last_scanned_block={self.last_scanned_block})"
        )


class Payout(models.Model):
    class Status(models.TextChoices):
        PENDING_CONFIRMATION = "PENDING_CONFIRMATION", "Pending Confirmation"
        REQUESTED = "REQUESTED", "Requested"
        PROCESSING = "PROCESSING", "Processing"
        COMPLETED = "COMPLETED", "Completed"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"
        EXPIRED = "EXPIRED", "Expired"

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="payouts",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="payouts",
    )
    provider = models.CharField(max_length=32, default="crypto_usdt")
    destination = models.CharField(max_length=128)
    notes = models.TextField(max_length=500, blank=True, default="")
    external_ref = models.CharField(max_length=128, null=True, blank=True)
    amount_gross = models.DecimalField(max_digits=12, decimal_places=2)
    fee_deducted = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    amount_net = models.DecimalField(max_digits=12, decimal_places=2)
    confirmation_token_hash = models.CharField(
        max_length=64, blank=True, null=True, db_index=True
    )
    confirmation_expires_at = models.DateTimeField(null=True, blank=True)
    confirmation_used_at = models.DateTimeField(null=True, blank=True)
    reminder_48h_sent_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.PENDING_CONFIRMATION,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "external_ref"],
                condition=models.Q(external_ref__isnull=False),
                name="unique_payout_provider_external_ref",
            ),
        ]

    def __str__(self):
        return f"Payout({self.id}, student={self.student_id}, net={self.amount_net}, status={self.status})"
