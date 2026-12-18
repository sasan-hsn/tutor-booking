import csv
import hashlib
import hmac
import io
import logging
import math
import re
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Optional
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.legal import extract_terms_version, load_terms_markdown
from accounts.models import Tenant
from booking.models import Booking
from notifications.models import Notification
from notifications.services import (
    create_and_send_notification,
    mark_order_notifications_as_read,
    mark_payment_notifications_as_read,
    schedule_user_ws_event,
    schedule_wallet_balance_updated,
)
from payments.eip55 import validate_bep20_address
from payments.exceptions import (
    ClaimRateLimitError,
    PayoutConflictError,
    PayoutInsufficientBalanceError,
    TopupOrderConflictError,
)
from payments.models import (
    Order,
    Payment,
    PaymentAddress,
    Payout,
    TenantPaymentAccount,
)
from payments.txhash import extract_txhash_from_reference, format_short_txhash
from portfolio.analytics import safe_record_backend_funnel_event
from portfolio.models import FunnelEvent
from wallet.exceptions import (
    TenantMismatchError,
    WalletFrozenError,
)
from wallet.models import LedgerEntry, Wallet
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    reconcile_wallet_balances,
)

if TYPE_CHECKING:
    from accounts.models import User
    from packages.models import PackageOffer

logger = logging.getLogger(__name__)

ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES = (
    Payment.Status.PENDING_VERIFICATION,
    Payment.Status.NEEDS_REVIEW,
    Payment.Status.COMPLETED,
)


def get_dust_threshold() -> Decimal:
    """Return the configured minimum single crypto/verified transfer floor."""
    return Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00")))).quantize(
        Decimal("0.01")
    )


_dust_threshold = get_dust_threshold


def _validate_topup_amount(
    tenant: "Tenant",
    amount: Decimal,
    currency: str,
    *,
    bypass_min_topup: bool = False,
) -> None:
    if not isinstance(amount, Decimal) or amount <= Decimal("0.00"):
        raise ValidationError("Amount must be a positive Decimal.")
    if bypass_min_topup:
        dust_floor = _dust_threshold()
        if amount < dust_floor:
            raise ValidationError(f"Amount must be at least {dust_floor} {currency}.")
    elif amount < tenant.min_topup_amount:
        raise ValidationError(
            f"Amount must be at least {tenant.min_topup_amount} {currency}."
        )


def get_active_crypto_receiving_address(
    tenant: "Tenant",
) -> Optional[PaymentAddress]:
    """Return the tenant's active crypto_usdt receiving address, if configured."""
    return (
        PaymentAddress.objects.filter(
            tenant=tenant,
            provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
            status=PaymentAddress.Status.ACTIVE,
        )
        .order_by("id")
        .first()
    )


def get_active_pending_order(
    tenant: "Tenant",
    student: "User",
) -> Optional[Order]:
    """Return the student's latest unexpired PENDING top-up order for the tenant."""
    return (
        Order.objects.filter(
            tenant=tenant,
            student=student,
            status=Order.Status.PENDING,
            expires_at__gt=timezone.now(),
        )
        .order_by("-created_at")
        .first()
    )


def is_crypto_ingestion_enabled(tenant: "Tenant") -> bool:
    """Return True when automated crypto_usdt ingestion is enabled for this tenant."""
    return TenantPaymentAccount.objects.filter(
        tenant=tenant,
        provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
        ingestion_enabled=True,
    ).exists()


def get_order_attempts_remaining(order: Order) -> int:
    """Return remaining TXID submission attempts for an Order under MAX_TXID_ATTEMPTS_PER_ORDER."""
    max_attempts = int(getattr(settings, "MAX_TXID_ATTEMPTS_PER_ORDER", 5))
    used = int(getattr(order, "txid_attempt_count", 0) or 0)
    return max(0, max_attempts - used)


def get_order_display_crypto_payment(order: Order) -> Optional[Payment]:
    """
    Return the active crypto_usdt Payment for an Order (PENDING_VERIFICATION,
    NEEDS_REVIEW, COMPLETED), or fall back to its latest crypto_usdt Payment.
    """
    qs = Payment.objects.filter(
        order=order,
        provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
    )
    active = (
        qs.filter(status__in=ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES)
        .order_by("-created_at", "-id")
        .first()
    )
    if active is not None:
        return active
    return qs.order_by("-created_at", "-id").first()


def build_crypto_payment_status_payload(payment: Payment) -> dict:
    """Serialize a crypto_usdt Payment status into a strictly user-safe dictionary."""
    from payments.providers.crypto_usdt import (
        get_user_safe_payment_messages,
        get_user_safe_review_reason,
    )

    status_message, error_message = get_user_safe_payment_messages(payment)
    payload = {
        "payment_id": payment.id,
        "order_id": payment.order_id,
        "status": payment.status,
        "payment_status": payment.status,
        "txhash": payment.txhash or "",
        "poll_url": reverse(
            "wallet:student_topup_payment_status",
            kwargs={"payment_id": payment.id},
        ),
        "net_amount": f"{payment.net_amount:.2f}",
        "currency": payment.currency,
        "message": status_message,
        "error_message": error_message,
        "review_reason": get_user_safe_review_reason(payment),
        "attempts_remaining": (
            get_order_attempts_remaining(payment.order)
            if payment.order_id is not None and payment.order is not None
            else None
        ),
    }
    if (
        payment.status == Payment.Status.COMPLETED
        and payment.order_id is not None
        and payment.order is not None
    ):
        order = payment.order
        payload["order_purpose"] = order.order_purpose
        if order.order_purpose == Order.Purpose.PACKAGE_CHECKOUT:
            minted_pkg = order.purchased_packages.first()
            if minted_pkg is not None:
                dur_opt = (
                    "regular_25" if minted_pkg.duration_minutes == 25 else "regular_50"
                )
                payload["fulfillment_outcome"] = "package_activated"
                payload["student_package_id"] = minted_pkg.id
                payload["redirect_url"] = (
                    f"{reverse('booking:student_booking')}"
                    f"?lesson_option={dur_opt}&student_package_id={minted_pkg.id}"
                )
            else:
                payload["fulfillment_outcome"] = "package_fallback"
                payload["redirect_url"] = reverse("wallet:student_wallet")
        elif order.order_purpose == Order.Purpose.SINGLE_LESSON_TOPUP:
            payload["fulfillment_outcome"] = "single_lesson_ready"
            payload["target_lesson_option"] = order.target_lesson_option
            payload["redirect_url"] = (
                f"{reverse('booking:student_booking')}"
                f"?lesson_option={order.target_lesson_option}"
            )
    return payload


def get_recent_expired_topup_orders(
    tenant: "Tenant",
    student: "User",
) -> list[Order]:
    """
    Return recent EXPIRED (or past-expiry un-swept PENDING) orders within
    TXID_SUBMISSION_MAX_DAYS that do not have a COMPLETED/NEEDS_REVIEW payment
    or manual claim, ordered newest-expired first.
    """
    now = timezone.now()
    max_days = int(getattr(settings, "TXID_SUBMISSION_MAX_DAYS", 7))
    cutoff = now - timedelta(days=max_days)

    excluded_order_ids = Payment.objects.filter(
        order_id__isnull=False,
        status__in=[
            Payment.Status.COMPLETED,
            Payment.Status.NEEDS_REVIEW,
        ],
    ).values("order_id")

    return list(
        Order.objects.filter(
            tenant=tenant,
            student=student,
            claimed_at__isnull=True,
            expires_at__gte=cutoff,
        )
        .filter(
            Q(status=Order.Status.EXPIRED)
            | Q(status=Order.Status.PENDING, expires_at__lte=now)
        )
        .exclude(id__in=excluded_order_ids)
        .order_by("-expires_at", "-id")
    )


def build_topup_order_payload(
    order: Order,
    tenant: "Tenant",
    viewer_tz: ZoneInfo,
    *,
    include_instructions: bool = True,
) -> dict:
    """Serialize a top-up Order for student wallet templates and JSON responses."""
    local_expires = to_viewer_local(order.expires_at, viewer_tz)
    ingestion_enabled = is_crypto_ingestion_enabled(tenant)
    latest_crypto_payment = get_order_display_crypto_payment(order)
    payment_status_data = (
        build_crypto_payment_status_payload(latest_crypto_payment)
        if latest_crypto_payment is not None
        else None
    )

    is_late_order = order.status == Order.Status.EXPIRED or (
        order.status == Order.Status.PENDING and order.expires_at <= timezone.now()
    )
    txid_submit_url = (
        reverse("wallet:student_topup_submit_late_txid", kwargs={"order_id": order.id})
        if is_late_order
        else reverse("wallet:student_topup_submit_txid", kwargs={"order_id": order.id})
    )

    payload = {
        "order_id": order.id,
        "order_status": order.status,
        "order_purpose": order.order_purpose,
        "target_offer_id": order.target_offer_id,
        "target_lesson_option": order.target_lesson_option,
        "locked_checkout_snapshot": order.locked_checkout_snapshot or {},
        "is_late_order": is_late_order,
        "amount": f"{order.amount:.2f}",
        "currency": order.currency,
        "expires_at_iso": order.expires_at.isoformat(),
        "expires_at_display": (
            local_expires.strftime("%b %d, %Y %H:%M") if local_expires else ""
        ),
        "already_claimed": order.claimed_at is not None,
        "claimed_txhash": order.claimed_txhash or "",
        "claim_url": reverse(
            "wallet:student_topup_claim", kwargs={"order_id": order.id}
        ),
        "cancel_url": reverse(
            "wallet:student_topup_cancel", kwargs={"order_id": order.id}
        ),
        "instructions_url": reverse(
            "wallet:student_order_instructions", kwargs={"order_id": order.id}
        ),
        "ingestion_enabled": ingestion_enabled,
        "txid_submit_url": txid_submit_url,
        "attempts_remaining": get_order_attempts_remaining(order),
        "payment_id": (
            payment_status_data["payment_id"] if payment_status_data else None
        ),
        "payment_status": (
            payment_status_data["payment_status"] if payment_status_data else None
        ),
        "txhash": payment_status_data["txhash"] if payment_status_data else "",
        "poll_url": payment_status_data["poll_url"] if payment_status_data else "",
        "error_message": (
            payment_status_data["error_message"] if payment_status_data else ""
        ),
        "status_message": (
            payment_status_data["message"] if payment_status_data else ""
        ),
        "net_amount": (
            payment_status_data["net_amount"] if payment_status_data else None
        ),
    }
    if include_instructions:
        from payments.qr import render_qr_data_uri

        snapshot = order.payment_instructions_snapshot or {}
        address = snapshot.get("address") or snapshot.get("receiving_address") or ""
        if not address:
            active_addr = get_active_crypto_receiving_address(tenant)
            address = active_addr.address if active_addr is not None else ""
        payload["address"] = address
        payload["qr_data_uri"] = render_qr_data_uri(address) if address else ""
    return payload


def _has_active_order_payment_or_claim(order: Order) -> bool:
    if order.claimed_at is not None:
        return True
    return Payment.objects.filter(
        order=order,
        status__in=ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES,
    ).exists()


def create_topup_order(
    *,
    tenant: "Tenant",
    student: "User",
    amount: Decimal,
    currency: str = "USD",
    idempotency_key: Optional[str] = None,
    order_purpose: str = Order.Purpose.WALLET_TOPUP,
    target_offer: Optional["PackageOffer"] = None,
    target_lesson_option: str = "",
    locked_checkout_snapshot: Optional[dict] = None,
    visitor_id: Optional[uuid.UUID] = None,
) -> Order:
    """
    Creates or returns an active unexpired pending top-up Order for the given student and tenant.
    Validates purpose invariants and minimum amount (min_topup_amount for WALLET_TOPUP,
    DUST_THRESHOLD for PACKAGE_CHECKOUT / SINGLE_LESSON_TOPUP).
    On replacement checkout, auto-cancels unclaimed payment-less PENDING orders and raises
    TopupOrderConflictError (409) when an active manual claim or crypto payment is in flight.
    """
    if order_purpose not in Order.Purpose.values:
        raise ValidationError(f"Unsupported order purpose: {order_purpose!r}.")

    is_checkout = order_purpose in (
        Order.Purpose.PACKAGE_CHECKOUT,
        Order.Purpose.SINGLE_LESSON_TOPUP,
    )
    _validate_topup_amount(
        tenant,
        amount,
        currency,
        bypass_min_topup=is_checkout,
    )

    if order_purpose == Order.Purpose.PACKAGE_CHECKOUT:
        if target_offer is None:
            raise ValidationError(
                "Target package offer is required for package checkout."
            )
        if target_offer.tenant_id != tenant.id:
            raise ValidationError("Target offer does not belong to this workspace.")
        if target_lesson_option:
            raise ValidationError(
                "Lesson option must be empty for package checkout orders."
            )
    elif order_purpose == Order.Purpose.SINGLE_LESSON_TOPUP:
        if target_lesson_option not in Order.ALLOWED_SINGLE_LESSON_OPTIONS:
            raise ValidationError(
                "Valid target_lesson_option is required for single-lesson checkout."
            )
        if target_offer is not None:
            raise ValidationError(
                "Target offer must be empty for single-lesson checkout orders."
            )
    else:
        if target_offer is not None or target_lesson_option:
            raise ValidationError(
                "Wallet top-up orders cannot specify a target offer or lesson option."
            )

    now = timezone.now()
    with transaction.atomic():
        pending_orders = list(
            Order.objects.select_for_update()
            .filter(
                tenant=tenant,
                student=student,
                status=Order.Status.PENDING,
                expires_at__gt=now,
            )
            .order_by("-created_at", "-id")
        )
        if pending_orders:
            existing_order = pending_orders[0]
            if (
                order_purpose == Order.Purpose.WALLET_TOPUP
                and existing_order.order_purpose == Order.Purpose.WALLET_TOPUP
            ):
                return existing_order

            for stale in pending_orders:
                if _has_active_order_payment_or_claim(stale):
                    raise TopupOrderConflictError(
                        "An active payment claim or verification is already in progress "
                        "for your current order. Please wait for it to finish before "
                        "starting a new checkout."
                    )
            for stale in pending_orders:
                stale.status = Order.Status.CANCELLED
                stale.save(update_fields=["status"])

        # Prioritize crypto_usdt active address, fallback to any active address for the tenant
        active_address = get_active_crypto_receiving_address(tenant)
        if active_address is None:
            active_address = (
                PaymentAddress.objects.filter(
                    tenant=tenant,
                    status=PaymentAddress.Status.ACTIVE,
                )
                .order_by("id")
                .first()
            )

        if active_address is None:
            raise ValidationError(
                "No active payment address configured for this tenant."
            )

        snapshot = {
            "provider": active_address.provider,
            "address": active_address.address,
            "receiving_address": active_address.address,
        }

        expiry_hours = getattr(settings, "ORDER_EXPIRY_HOURS", 24)
        expires_at = now + timedelta(hours=expiry_hours)

        if not idempotency_key:
            idempotency_key = f"tenant_{tenant.id}:order_{uuid.uuid4().hex}"

        order = Order.objects.create(
            tenant=tenant,
            student=student,
            amount=amount,
            currency=currency,
            status=Order.Status.PENDING,
            order_purpose=order_purpose,
            target_offer=target_offer,
            target_lesson_option=target_lesson_option,
            locked_checkout_snapshot=dict(locked_checkout_snapshot or {}),
            payment_instructions_snapshot=snapshot,
            idempotency_key=idempotency_key,
            expires_at=expires_at,
        )
        safe_record_backend_funnel_event(
            tenant=tenant,
            event_name=FunnelEvent.EventName.ORDER_INITIATED,
            visitor_id=visitor_id,
            user=student,
            prefer_signup_visitor=True,
            metadata={
                "order_id": order.id,
                "order_purpose": order.order_purpose,
                "currency": order.currency,
            },
        )
        return order


def _lock_owned_pending_order(
    *,
    tenant: "Tenant",
    student: "User",
    order: Order,
    action_label: str,
    action_past: str,
) -> Order:
    """Lock an Order row and enforce tenant/student ownership, PENDING status, and unclaimed state."""
    locked_order = Order.objects.select_for_update().get(pk=order.pk)

    if locked_order.tenant_id != tenant.id:
        raise PermissionDenied("This top-up order does not belong to this workspace.")
    if locked_order.student_id != student.id:
        raise PermissionDenied(
            f"You do not have permission to {action_label} this top-up order."
        )
    if locked_order.status != Order.Status.PENDING:
        raise TopupOrderConflictError(
            f"Only pending top-up orders can be {action_past}."
        )
    if locked_order.claimed_at is not None:
        raise TopupOrderConflictError(
            "A payment claim has already been submitted for this order."
        )
    if Payment.objects.filter(
        order=locked_order,
        status__in=ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES,
    ).exists():
        raise TopupOrderConflictError(
            "An on-chain payment verification is already active or completed for this order."
        )
    return locked_order


def _enforce_manual_claim_rate_limit(
    *,
    tenant: "Tenant",
    student: "User",
    now: datetime,
) -> None:
    """
    Enforce a per-(tenant, student) sliding-window cap and cooldown on manual
    Payment Claims after repeated declined claims (default: 2+ declines -> 30m
    cooldown; 3 declines in 24h -> block for remainder of 24h window).
    """
    window_hours = int(getattr(settings, "CLAIM_DECLINE_WINDOW_HOURS", 24))
    max_per_window = int(getattr(settings, "CLAIM_DECLINE_MAX_PER_WINDOW", 3))
    cooldown_threshold = int(getattr(settings, "CLAIM_DECLINE_COOLDOWN_THRESHOLD", 2))
    cooldown_minutes = int(getattr(settings, "CLAIM_DECLINE_COOLDOWN_MINUTES", 30))

    window_cutoff = now - timedelta(hours=window_hours)
    recent_declined_ats = list(
        Order.objects.filter(
            tenant=tenant,
            student=student,
            status=Order.Status.REJECTED,
            claim_declined_at__gte=window_cutoff,
        )
        .order_by("-claim_declined_at")
        .values_list("claim_declined_at", flat=True)
    )
    if not recent_declined_ats:
        return

    if len(recent_declined_ats) >= max_per_window:
        oldest_in_window = recent_declined_ats[max_per_window - 1]
        reset_at = oldest_in_window + timedelta(hours=window_hours)
        retry_after = max(1, int((reset_at - now).total_seconds()))
        raise ClaimRateLimitError(
            "You have reached the 24-hour limit for manual payment claims after multiple declined submissions. "
            "Please wait before submitting another manual claim or use automated TXID verification.",
            retry_after_seconds=retry_after,
        )

    if len(recent_declined_ats) >= cooldown_threshold and cooldown_minutes > 0:
        cooldown_until = recent_declined_ats[0] + timedelta(minutes=cooldown_minutes)
        if now < cooldown_until:
            retry_after = max(1, int((cooldown_until - now).total_seconds()))
            remaining_minutes = max(1, math.ceil(retry_after / 60))
            unit = "minute" if remaining_minutes == 1 else "minutes"
            raise ClaimRateLimitError(
                f"Please wait {remaining_minutes} {unit} before submitting another manual payment claim, "
                "or use automated TXID verification.",
                retry_after_seconds=retry_after,
            )


def submit_topup_claim(
    *,
    tenant: "Tenant",
    student: "User",
    order: Order,
    txhash: str = "",
    paid_at: Optional[datetime] = None,
) -> Order:
    """
    Record a student's "I Have Paid" claim on an unexpired PENDING top-up Order,
    dispatch an in-platform notification to the teacher, and enqueue a teacher email
    alert on transaction commit.
    """
    clean_txhash = (txhash or "").strip()
    if len(clean_txhash) > 128:
        raise ValidationError(
            "Transaction hash / reference must be 128 characters or fewer."
        )

    if paid_at is not None and timezone.is_naive(paid_at):
        raise ValidationError("Transfer timestamp must include timezone information.")

    with transaction.atomic():
        locked_order = _lock_owned_pending_order(
            tenant=tenant,
            student=student,
            order=order,
            action_label="claim",
            action_past="claimed",
        )

        now = timezone.now()
        if locked_order.expires_at <= now:
            raise TopupOrderConflictError(
                "This top-up order has expired. Please start a new top-up."
            )

        _enforce_manual_claim_rate_limit(
            tenant=tenant,
            student=student,
            now=now,
        )

        effective_paid_at = paid_at if paid_at is not None else now
        locked_order.claimed_at = now
        locked_order.claimed_txhash = clean_txhash
        locked_order.claimed_paid_at = effective_paid_at
        locked_order.save(
            update_fields=["claimed_at", "claimed_txhash", "claimed_paid_at"]
        )

        teacher_user = tenant.teacher_profile.user
        student_name = get_user_display_name(student)
        tx_suffix = f" (Ref: {clean_txhash})" if clean_txhash else ""
        create_and_send_notification(
            recipient=teacher_user,
            actor=student,
            event_type=Notification.EventType.TOPUP_CLAIM_SUBMITTED,
            level=Notification.Level.INFO,
            title="New Top-Up Payment Claim",
            message=(
                f"{student_name} claimed a ${locked_order.amount:.2f} "
                f"{locked_order.currency} top-up deposit{tx_suffix}."
            ),
            action_url=f"{reverse('payments:teacher_finance')}?claim_id={locked_order.id}",
            metadata={
                "order_id": locked_order.id,
                "student_id": student.id,
                "amount": f"{locked_order.amount:.2f}",
                "currency": locked_order.currency,
                "claimed_txhash": clean_txhash,
            },
        )

        import payments.tasks as payment_tasks

        transaction.on_commit(
            lambda oid=locked_order.id: payment_tasks.safe_send_topup_claim_alert(oid)
        )

        order.claimed_at = locked_order.claimed_at
        order.claimed_txhash = locked_order.claimed_txhash
        order.claimed_paid_at = locked_order.claimed_paid_at

        logger.info(
            "Top-up claim submitted: order_id=%s tenant_id=%s student_id=%s txhash=%s",
            locked_order.id,
            tenant.id,
            student.id,
            clean_txhash or "<none>",
        )
        return locked_order


def cancel_pending_topup_order(
    *,
    tenant: "Tenant",
    student: "User",
    order: Order,
) -> Order:
    """
    Cancel an unclaimed PENDING top-up Order for the owning student and tenant so
    the student can initiate a new order with a corrected amount.
    """
    with transaction.atomic():
        locked_order = _lock_owned_pending_order(
            tenant=tenant,
            student=student,
            order=order,
            action_label="cancel",
            action_past="cancelled",
        )
        locked_order.status = Order.Status.CANCELLED
        locked_order.save(update_fields=["status"])
        order.status = locked_order.status

        logger.info(
            "Pending top-up order cancelled: order_id=%s tenant_id=%s student_id=%s",
            locked_order.id,
            tenant.id,
            student.id,
        )
        return locked_order


def schedule_topup_claim_declined_notification(
    *,
    order: Order,
    reason: str,
) -> None:
    """
    Auto-mark the teacher's unread TOPUP_CLAIM_SUBMITTED notification for `order`
    as read, create a deduplicated student TOPUP_REJECTED notification, emit a
    live topup_status_updated (order_status=REJECTED) WS event, and enqueue the
    declined-claim email on transaction commit.
    """
    teacher_profile = getattr(order.tenant, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None) if teacher_profile else None
    if teacher_user is not None:
        mark_order_notifications_as_read(
            recipient=teacher_user,
            order_id=order.id,
            event_types=[Notification.EventType.TOPUP_CLAIM_SUBMITTED],
        )

    clean_reason = (reason or order.claim_decline_reason or "").strip()
    dedup_key = f"claim_declined:{order.id}"
    reason_suffix = f" Reason: {clean_reason}" if clean_reason else ""
    ws_message = (
        f"Your payment claim for Order #{order.id} was declined: {clean_reason}"
        if clean_reason
        else f"Your payment claim for Order #{order.id} was declined."
    )

    _create_dedup_notification(
        recipient=order.student,
        event_type=Notification.EventType.TOPUP_REJECTED,
        level=Notification.Level.WARNING,
        title="Payment Claim Declined",
        message=(
            f"Your ${order.amount:.2f} {order.currency} payment claim for "
            f"Order #{order.id} was declined.{reason_suffix}"
        ),
        action_url=reverse("wallet:student_wallet"),
        dedup_key=dedup_key,
        metadata={
            "order_id": order.id,
            "claimed_txhash": order.claimed_txhash or "",
            "reason": clean_reason,
        },
    )

    schedule_user_ws_event(
        user_id=order.student_id,
        label="top-up claim declined update",
        payload={
            "type": "topup_status_updated",
            "payment_id": None,
            "order_id": order.id,
            "tenant_id": order.tenant_id,
            "txhash": order.claimed_txhash or "",
            "order_status": Order.Status.REJECTED,
            "status": Order.Status.REJECTED,
            "reason": clean_reason,
            "message": ws_message,
        },
    )

    import payments.tasks as payment_tasks

    transaction.on_commit(
        lambda oid=order.id: payment_tasks.safe_send_topup_claim_declined_email(oid)
    )


def decline_topup_claim(
    *,
    tenant: "Tenant",
    order: Order,
    reason: str,
    admin_user: "User",
) -> Order:
    """
    Formally decline a student's manual Payment Claim on a PENDING Order with a
    mandatory reason (<= 200 chars), transitioning the Order to terminal REJECTED
    under Order.objects.select_for_update() while preserving claimed_* audit fields.
    """
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationError(
            "Please provide a reason for declining this payment claim."
        )
    if len(clean_reason) > 200:
        raise ValidationError("Decline reason must be 200 characters or fewer.")

    with transaction.atomic():
        locked_order = (
            Order.objects.select_for_update()
            .select_related("student", "tenant__teacher_profile__user")
            .get(pk=order.pk)
        )

        if locked_order.tenant_id != tenant.id:
            raise PermissionDenied(
                "This top-up order does not belong to this workspace."
            )
        if locked_order.status != Order.Status.PENDING:
            raise TopupOrderConflictError("Only pending top-up claims can be declined.")
        if locked_order.claimed_at is None:
            raise TopupOrderConflictError(
                "This top-up order does not have a submitted payment claim."
            )
        if Payment.objects.filter(
            order=locked_order,
            status__in=ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES,
        ).exists():
            raise TopupOrderConflictError(
                "An active or completed payment is already linked to this order."
            )

        now = timezone.now()
        locked_order.status = Order.Status.REJECTED
        locked_order.claim_declined_at = now
        locked_order.claim_declined_by = admin_user
        locked_order.claim_decline_reason = clean_reason
        locked_order.save(
            update_fields=[
                "status",
                "claim_declined_at",
                "claim_declined_by",
                "claim_decline_reason",
            ]
        )

        schedule_topup_claim_declined_notification(
            order=locked_order,
            reason=clean_reason,
        )

        order.status = locked_order.status
        order.claim_declined_at = locked_order.claim_declined_at
        order.claim_declined_by = locked_order.claim_declined_by
        order.claim_declined_by_id = locked_order.claim_declined_by_id
        order.claim_decline_reason = locked_order.claim_decline_reason

        logger.info(
            "Top-up claim declined: order_id=%s tenant_id=%s student_id=%s admin_user_id=%s",
            locked_order.id,
            tenant.id,
            locked_order.student_id,
            getattr(admin_user, "id", None),
        )
        return locked_order


def resolve_payment_student(payment: Payment) -> Optional["User"]:
    """Return the student associated with a Payment via its Order or claimed_by."""
    if getattr(payment, "order", None) is not None:
        return payment.order.student
    return payment.claimed_by


def extract_payment_notes(payment: Payment) -> str:
    """Return any teacher/admin verification or override notes stored on a Payment."""
    meta = payment.raw_metadata or {}
    if payment.provider == DEFAULT_RECEIVING_ADDRESS_PROVIDER:
        raw = (
            meta.get("notes")
            or meta.get("manual_credit_note")
            or meta.get("override_reason")
            or ""
        )
    else:
        raw = meta.get("notes") or ""
    return str(raw).strip()


def lock_order_then_payment(
    *,
    payment: Payment,
    initial_order_id: Optional[int] = None,
) -> tuple[Optional[Order], Payment]:
    """
    Acquire row locks inside an active transaction strictly in Order -> Payment order.
    Raises ValidationError if order linkage changes concurrently or tenant mismatches.
    """
    order_id = initial_order_id if initial_order_id is not None else payment.order_id
    if order_id is None:
        order_id = (
            Payment.objects.filter(pk=payment.pk)
            .values_list("order_id", flat=True)
            .first()
        )

    locked_order = None
    if order_id is not None:
        locked_order = Order.objects.select_for_update().get(pk=order_id)
        if locked_order.tenant_id != payment.tenant_id:
            raise ValidationError("Order and Payment tenant mismatch.")

    locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if locked_payment.order_id is not None and (
        locked_order is None or locked_order.id != locked_payment.order_id
    ):
        raise ValidationError(
            "Payment order linkage changed concurrently; retry under Order lock."
        )
    if locked_order is not None and locked_order.tenant_id != locked_payment.tenant_id:
        raise ValidationError("Order and Payment tenant mismatch.")

    return locked_order, locked_payment


def _build_topup_ledger_description(payment: Payment) -> str:
    """Build the provider-aware immutable LedgerEntry description for a credited Payment."""
    if payment.provider == DEFAULT_RECEIVING_ADDRESS_PROVIDER:
        tx_ref = payment.txhash or payment.external_id
        return f"BEP-20 USDT deposit: {tx_ref}"[:255]
    return f"Manual top-up: {payment.external_id}"[:255]


_PACKAGE_FALLBACK_REASON_TEXT: dict[str, str] = {
    "order_grace_expired": "your checkout order expired past the auto-activation grace window",
    "wallet_frozen": "your wallet is currently frozen",
    "insufficient_balance": (
        "your available balance after the deposit was less than the package total"
    ),
    "order_already_fulfilled": "this package checkout order was already fulfilled",
}


def _describe_package_fallback_reason(reason: str) -> str:
    return _PACKAGE_FALLBACK_REASON_TEXT.get(
        reason,
        "automatic package activation could not be completed",
    )


def _dispatch_post_credit_outcomes(
    *,
    locked_payment: Payment,
    locked_order: Optional[Order],
    locked_wallet: Wallet,
    credit_entry: LedgerEntry,
    student: "User",
    fulfillment_result,
) -> None:
    is_crypto = locked_payment.provider == DEFAULT_RECEIVING_ADDRESS_PROVIDER
    if is_crypto:
        resolve_topup_needs_review_notifications(payment=locked_payment)

    if fulfillment_result is not None:
        if fulfillment_result.outcome == "package_activated":
            pkg = fulfillment_result.student_package
            dur_opt = "regular_25" if pkg.duration_minutes == 25 else "regular_50"
            redirect_url = (
                f"{reverse('booking:student_booking')}"
                f"?lesson_option={dur_opt}&student_package_id={pkg.id}"
            )
            title = (
                "Deposit Verified & Package Activated"
                if is_crypto
                else "Top-Up Credited & Package Activated"
            )
            verb = "verified" if is_crypto else "credited"
            _create_dedup_notification(
                recipient=student,
                event_type=Notification.EventType.PACKAGE_ACTIVATED,
                level=Notification.Level.SUCCESS,
                title=title,
                message=(
                    f"Your ${locked_payment.net_amount:.2f} {locked_payment.currency} "
                    f"deposit was {verb} and your {pkg.title} package "
                    f"({pkg.total_credits} lessons) is now active."
                ),
                action_url=redirect_url,
                dedup_key=f"package_activated_payment:{locked_payment.id}",
                metadata={
                    "payment_id": locked_payment.id,
                    "order_id": locked_payment.order_id,
                    "student_package_id": pkg.id,
                    "fulfillment_outcome": "package_activated",
                },
            )
            if is_crypto:
                schedule_payment_topup_status_updated(
                    payment=locked_payment,
                    student_id=student.id,
                    message=f"Deposit verified & {pkg.title} package activated.",
                    extra_payload={
                        "fulfillment_outcome": "package_activated",
                        "student_package_id": pkg.id,
                        "redirect_url": redirect_url,
                    },
                )
        else:
            schedule_wallet_balance_updated(
                locked_wallet,
                entry_id=credit_entry.id,
                entry_type=credit_entry.entry_type,
                amount=credit_entry.amount,
            )
            reason_text = _describe_package_fallback_reason(
                fulfillment_result.fallback_reason
            )
            redirect_url = reverse("wallet:student_wallet")
            _create_dedup_notification(
                recipient=student,
                event_type=Notification.EventType.TOPUP_CREDITED,
                level=Notification.Level.INFO,
                title="Deposit Credited to Available Balance",
                message=(
                    f"+${locked_payment.net_amount:.2f} {locked_payment.currency} has been "
                    f"credited to your available balance ({reason_text})."
                ),
                action_url=redirect_url,
                dedup_key=f"topup_credited:{locked_payment.id}",
                metadata={
                    "payment_id": locked_payment.id,
                    "order_id": locked_payment.order_id,
                    "txhash": locked_payment.txhash or "",
                    "amount": f"{locked_payment.net_amount:.2f}",
                    "currency": locked_payment.currency,
                    "fulfillment_outcome": "package_fallback",
                    "fallback_reason": fulfillment_result.fallback_reason,
                },
            )
            if is_crypto:
                schedule_payment_topup_status_updated(
                    payment=locked_payment,
                    student_id=student.id,
                    message=(f"Deposit credited to available balance ({reason_text})."),
                    extra_payload={
                        "fulfillment_outcome": "package_fallback",
                        "fallback_reason": fulfillment_result.fallback_reason,
                        "redirect_url": redirect_url,
                    },
                )
    elif (
        locked_order is not None
        and locked_order.order_purpose == Order.Purpose.SINGLE_LESSON_TOPUP
    ):
        redirect_url = (
            f"{reverse('booking:student_booking')}"
            f"?lesson_option={locked_order.target_lesson_option}"
        )
        if is_crypto:
            _create_dedup_notification(
                recipient=student,
                event_type=Notification.EventType.TOPUP_CREDITED,
                level=Notification.Level.SUCCESS,
                title="Deposit Credited – Ready to Book",
                message=(
                    f"+${locked_payment.net_amount:.2f} {locked_payment.currency} from your "
                    "BEP-20 USDT deposit has been credited to your wallet. "
                    "You can now book your lesson."
                ),
                action_url=redirect_url,
                dedup_key=f"topup_credited:{locked_payment.id}",
                metadata={
                    "payment_id": locked_payment.id,
                    "order_id": locked_payment.order_id,
                    "txhash": locked_payment.txhash or "",
                    "amount": f"{locked_payment.net_amount:.2f}",
                    "currency": locked_payment.currency,
                    "fulfillment_outcome": "single_lesson_ready",
                    "target_lesson_option": locked_order.target_lesson_option,
                },
            )
            schedule_payment_topup_status_updated(
                payment=locked_payment,
                student_id=student.id,
                message="Deposit verified! Redirecting to book your lesson.",
                extra_payload={
                    "fulfillment_outcome": "single_lesson_ready",
                    "target_lesson_option": locked_order.target_lesson_option,
                    "redirect_url": redirect_url,
                },
            )
    elif is_crypto:
        schedule_topup_credited_notification(
            payment=locked_payment,
            student=student,
        )
        schedule_payment_topup_status_updated(
            payment=locked_payment,
            student_id=student.id,
        )


def mark_payment_successful(
    *,
    payment: Payment,
    raw_metadata: Optional[dict] = None,
    target_offer: Optional["PackageOffer"] = None,
) -> Payment:
    """
    Marks a payment as COMPLETED and credits the student's wallet atomically.
    For PACKAGE_CHECKOUT orders or explicit manual target_offer fulfillment,
    executes atomic Auto-Fulfill under Order -> Payment -> Wallet -> StudentPackage
    locks while suppressing intermediate balance WS flicker and sending a single
    unified notification, status frame, and receipt email on commit.
    """
    from packages.services import fulfill_package_order

    with transaction.atomic():
        locked_order, locked_payment = lock_order_then_payment(payment=payment)

        if locked_payment.status == Payment.Status.COMPLETED:
            return locked_payment

        if locked_payment.status in (Payment.Status.REJECTED, Payment.Status.FAILED):
            raise ValidationError(
                f"Cannot mark payment in '{locked_payment.status}' status as successful."
            )

        if locked_order is not None and locked_order.status in (
            Order.Status.CANCELLED,
            Order.Status.REJECTED,
        ):
            raise TopupOrderConflictError(
                "Cancelled or declined top-up orders cannot be completed."
            )

        student = locked_order.student if locked_order else locked_payment.claimed_by
        if student is None:
            raise ValidationError("Payment has no associated student.")

        wallet = get_or_create_wallet(
            tenant=locked_payment.tenant,
            user=student,
            currency=locked_payment.currency,
        )
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)

        is_package_checkout = (
            locked_order is not None
            and locked_order.order_purpose == Order.Purpose.PACKAGE_CHECKOUT
        ) or (target_offer is not None)

        idempotency_key = (
            f"tenant:{locked_payment.tenant_id}:payment:{locked_payment.id}:credit"
        )
        credit_entry = credit_wallet(
            tenant=locked_payment.tenant,
            wallet=locked_wallet,
            amount=locked_payment.net_amount,
            idempotency_key=idempotency_key,
            reference_id=locked_payment.external_id,
            description=_build_topup_ledger_description(locked_payment),
            emit_ws_event=not is_package_checkout,
        )

        now = timezone.now()
        fulfillment_result = None
        if is_package_checkout:
            fulfillment_result = fulfill_package_order(
                locked_order=locked_order,
                locked_payment=locked_payment,
                locked_wallet=locked_wallet,
                now=now,
                target_offer=target_offer,
            )

        locked_payment.status = Payment.Status.COMPLETED
        locked_payment.completed_at = now
        meta = dict(locked_payment.raw_metadata or {})
        if raw_metadata:
            meta.update(raw_metadata)
        if fulfillment_result is not None:
            meta["fulfillment_outcome"] = fulfillment_result.outcome
            if fulfillment_result.student_package is not None:
                meta["student_package_id"] = fulfillment_result.student_package.id
                meta["student_package_title"] = fulfillment_result.student_package.title
            if fulfillment_result.fallback_reason:
                meta["fallback_reason"] = fulfillment_result.fallback_reason
        elif (
            locked_order is not None
            and locked_order.order_purpose == Order.Purpose.SINGLE_LESSON_TOPUP
        ):
            meta["fulfillment_outcome"] = "single_lesson_ready"
            meta["target_lesson_option"] = locked_order.target_lesson_option
        locked_payment.raw_metadata = meta
        locked_payment.save(update_fields=["status", "completed_at", "raw_metadata"])

        if locked_order and locked_order.status in (
            Order.Status.PENDING,
            Order.Status.EXPIRED,
        ):
            locked_order.status = Order.Status.COMPLETED
            locked_order.completed_at = now
            locked_order.save(update_fields=["status", "completed_at"])

        payment_order_purpose = (
            locked_order.order_purpose
            if locked_order is not None
            else ("manual_package" if target_offer is not None else "manual_topup")
        )
        safe_record_backend_funnel_event(
            tenant=locked_payment.tenant,
            event_name=FunnelEvent.EventName.PAYMENT_COMPLETED,
            user=student,
            prefer_signup_visitor=True,
            metadata={
                "payment_id": locked_payment.id,
                "provider": locked_payment.provider,
                "order_purpose": payment_order_purpose,
                "currency": locked_payment.currency,
            },
        )

        _dispatch_post_credit_outcomes(
            locked_payment=locked_payment,
            locked_order=locked_order,
            locked_wallet=locked_wallet,
            credit_entry=credit_entry,
            student=student,
            fulfillment_result=fulfillment_result,
        )

        import payments.tasks as payment_tasks

        transaction.on_commit(
            lambda pid=locked_payment.id: payment_tasks.safe_send_topup_credited_email(
                pid
            )
        )

        payment.status = locked_payment.status
        payment.completed_at = locked_payment.completed_at
        payment.raw_metadata = locked_payment.raw_metadata
        payment.order_id = locked_payment.order_id
        if payment.order and locked_order:
            payment.order.status = locked_order.status
            payment.order.completed_at = locked_order.completed_at

        return locked_payment


def _create_dedup_notification(
    *,
    recipient,
    event_type: str,
    title: str,
    message: str,
    dedup_key: str,
    actor=None,
    level: str = Notification.Level.INFO,
    action_url: str = "",
    metadata: Optional[dict] = None,
) -> Optional[Notification]:
    """
    Create and schedule a WebSocket Notification at most once per (recipient, event_type, dedup_key).
    Runs inside the caller's transaction so rollbacks revert the notification cleanly.
    """
    if Notification.objects.filter(
        recipient=recipient,
        event_type=event_type,
        metadata__dedup_key=dedup_key,
    ).exists():
        return None

    payload_meta = dict(metadata or {})
    payload_meta["dedup_key"] = dedup_key
    return create_and_send_notification(
        recipient=recipient,
        actor=actor,
        event_type=event_type,
        level=level,
        title=title,
        message=message,
        action_url=action_url,
        metadata=payload_meta,
    )


def schedule_payment_topup_status_updated(
    *,
    payment: Payment,
    student_id: Optional[int] = None,
    message: str = "",
    extra_payload: Optional[dict] = None,
) -> None:
    """
    Emit a live topup_status_updated WebSocket frame on transaction commit so the
    student UI updates immediately when verification reaches a terminal or review state.
    """
    resolved_student = (
        student_id
        if student_id is not None
        else getattr(resolve_payment_student(payment), "id", None)
    )
    if resolved_student is None:
        return

    meta = payment.raw_metadata or {}
    payload = {
        "type": "topup_status_updated",
        "payment_id": payment.id,
        "order_id": payment.order_id,
        "tenant_id": payment.tenant_id,
        "txhash": payment.txhash or "",
        "status": payment.status,
        "review_reason": meta.get("review_reason") or "",
        "failure_reason": meta.get("failure_reason") or "",
        "message": message,
    }
    if extra_payload:
        payload.update(extra_payload)
    schedule_user_ws_event(
        user_id=resolved_student,
        label="top-up status update",
        payload=payload,
    )


def resolve_topup_needs_review_notifications(
    *, payment: Payment
) -> tuple[list[int], int]:
    """
    Mark any unread TOPUP_NEEDS_REVIEW notification for `payment` as read and
    emit a notification_read WebSocket event to the teacher on commit.
    """
    teacher_profile = getattr(payment.tenant, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None) if teacher_profile else None
    if teacher_user is None:
        return [], 0

    return mark_payment_notifications_as_read(
        recipient=teacher_user,
        payment_id=payment.id,
        event_types=[Notification.EventType.TOPUP_NEEDS_REVIEW],
    )


def schedule_topup_needs_review_notification(*, payment: Payment) -> None:
    """
    Create a deduplicated teacher Notification for a NEEDS_REVIEW crypto deposit,
    dispatch the corresponding teacher email on commit, and emit the live student
    status update frame independently of teacher profile presence.
    """
    student = resolve_payment_student(payment)
    if student is not None:
        schedule_payment_topup_status_updated(
            payment=payment,
            student_id=student.id,
        )

    teacher_profile = getattr(payment.tenant, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None) if teacher_profile else None
    if teacher_user is None:
        return

    meta = payment.raw_metadata or {}
    review_reason = str(meta.get("review_reason") or "needs_review").strip()
    dedup_key = f"needs_review:{payment.id}:{review_reason}"
    student_label = (
        get_user_display_name(student)
        if student is not None
        else "Unassigned / Unasserted"
    )
    reason_label = review_reason.replace("_", " ")

    _create_dedup_notification(
        recipient=teacher_user,
        actor=student,
        event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
        level=Notification.Level.WARNING,
        title="Crypto Deposit Needs Review",
        message=(
            f"${payment.net_amount:.2f} {payment.currency} BEP-20 USDT deposit "
            f"({student_label}) flagged for review ({reason_label})."
        ),
        action_url=reverse("payments:teacher_finance"),
        dedup_key=dedup_key,
        metadata={
            "payment_id": payment.id,
            "order_id": payment.order_id,
            "txhash": payment.txhash or "",
            "review_reason": review_reason,
            "amount": f"{payment.net_amount:.2f}",
            "currency": payment.currency,
        },
    )

    import payments.tasks as payment_tasks

    transaction.on_commit(
        lambda pid=payment.id, rr=review_reason: payment_tasks.safe_send_topup_needs_review_email(
            pid, rr
        )
    )


def schedule_topup_security_alert(
    *,
    tenant: "Tenant",
    student: "User",
    order: Optional[Order],
    txhash: str,
) -> None:
    """
    Create a deduplicated teacher TOPUP_SECURITY_ALERT Notification and enqueue
    the high-priority security alert email on transaction commit.
    """
    teacher_profile = getattr(tenant, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None) if teacher_profile else None
    if teacher_user is None:
        return

    clean_txhash = txhash.lower()
    dedup_key = (
        f"security_alert:tenant_{tenant.id}:student_{student.id}:tx_{clean_txhash}"
    )
    student_name = get_user_display_name(student)

    _create_dedup_notification(
        recipient=teacher_user,
        actor=student,
        event_type=Notification.EventType.TOPUP_SECURITY_ALERT,
        level=Notification.Level.WARNING,
        title="Duplicate TXID Attempt Blocked",
        message=(
            f"{student_name} attempted to submit an already-recorded transaction hash "
            f"({format_short_txhash(clean_txhash)})."
        ),
        action_url=reverse("payments:teacher_finance"),
        dedup_key=dedup_key,
        metadata={
            "tenant_id": tenant.id,
            "student_id": student.id,
            "order_id": getattr(order, "id", None),
            "txhash": clean_txhash,
        },
    )

    import payments.tasks as payment_tasks

    order_id = getattr(order, "id", None)
    transaction.on_commit(
        lambda tid=tenant.id, sid=student.id, oid=order_id, tx=clean_txhash: payment_tasks.safe_send_topup_security_alert_email(
            tid, sid, oid, tx
        )
    )


def schedule_topup_credited_notification(
    *,
    payment: Payment,
    student: Optional["User"] = None,
) -> None:
    """
    Create a deduplicated student TOPUP_CREDITED Notification for a completed crypto deposit.
    """
    target_student = student or resolve_payment_student(payment)
    if target_student is None:
        return

    dedup_key = f"topup_credited:{payment.id}"
    _create_dedup_notification(
        recipient=target_student,
        event_type=Notification.EventType.TOPUP_CREDITED,
        level=Notification.Level.SUCCESS,
        title="Wallet Deposit Credited",
        message=(
            f"+${payment.net_amount:.2f} {payment.currency} from your BEP-20 USDT deposit "
            f"has been credited to your wallet."
        ),
        action_url=reverse("wallet:student_wallet"),
        dedup_key=dedup_key,
        metadata={
            "payment_id": payment.id,
            "order_id": payment.order_id,
            "txhash": payment.txhash or "",
            "amount": f"{payment.net_amount:.2f}",
            "currency": payment.currency,
        },
    )


def schedule_topup_rejected_notification(
    *,
    payment: Payment,
    reason: str = "",
) -> None:
    """
    Create a deduplicated student TOPUP_REJECTED Notification and enqueue the
    rejection email strictly on transaction commit.
    """
    student = resolve_payment_student(payment)
    if student is None:
        return

    resolved_reason = (
        reason or (payment.raw_metadata or {}).get("rejection_reason") or ""
    ).strip()
    dedup_key = f"topup_rejected:{payment.id}"
    reason_suffix = f" Reason: {resolved_reason}" if resolved_reason else ""

    _create_dedup_notification(
        recipient=student,
        event_type=Notification.EventType.TOPUP_REJECTED,
        level=Notification.Level.WARNING,
        title="Deposit Review Rejected",
        message=(
            f"Your BEP-20 USDT deposit review could not be approved.{reason_suffix}"
        ),
        action_url=reverse("wallet:student_wallet"),
        dedup_key=dedup_key,
        metadata={
            "payment_id": payment.id,
            "order_id": payment.order_id,
            "txhash": payment.txhash or "",
            "reason": resolved_reason,
        },
    )

    import payments.tasks as payment_tasks

    schedule_payment_topup_status_updated(
        payment=payment,
        student_id=student.id,
        message=(
            f"Your deposit review was rejected: {resolved_reason}"
            if resolved_reason
            else "Your deposit review was rejected."
        ),
    )

    transaction.on_commit(
        lambda pid=payment.id, r=resolved_reason: payment_tasks.safe_send_topup_rejected_email(
            pid, r
        )
    )


def schedule_topup_failed_notification(
    *,
    payment: Payment,
    failure_reason: str,
    title: str,
    message: str,
) -> None:
    """
    Create a deduplicated student Notification (reusing TOPUP_REJECTED with WARNING
    level) and emit a live topup_status_updated WebSocket frame on commit when
    automated TXID verification transitions to FAILED.
    """
    student = resolve_payment_student(payment)
    if student is None:
        return

    dedup_key = f"topup_failed:{payment.id}:{failure_reason}"

    _create_dedup_notification(
        recipient=student,
        event_type=Notification.EventType.TOPUP_REJECTED,
        level=Notification.Level.WARNING,
        title=title,
        message=message,
        action_url=reverse("wallet:student_wallet"),
        dedup_key=dedup_key,
        metadata={
            "payment_id": payment.id,
            "order_id": payment.order_id,
            "txhash": payment.txhash or "",
            "failure_reason": failure_reason,
        },
    )
    schedule_payment_topup_status_updated(
        payment=payment,
        student_id=student.id,
        message=message,
    )


def build_manual_external_id(tenant_id: int, reference_id: str) -> str:
    """Return the prefixed external_id used for manual top-up Payments."""
    return f"tenant_{tenant_id}:manual_{reference_id.strip()}"


def process_manual_topup(
    *,
    tenant: "Tenant",
    student: "User",
    amount: Decimal,
    reference_id: str,
    admin_user: "User",
    notes: str = "",
    idempotency_key: Optional[str] = None,
    target_offer: Optional["PackageOffer"] = None,
) -> Payment:
    """
    Ingests and fulfills an offline manual deposit from a student verified by an admin/teacher.
    When `target_offer` is provided, bypasses tenant min_topup_amount (still requiring
    amount > $0.00), validates active offer + PRIVATE eligibility + combined balance under
    Payment -> Wallet lock order, credits the full amount, and atomically locks StudentPackage.
    """
    from packages.services import validate_manual_topup_offer_eligibility

    _validate_topup_amount(
        tenant,
        amount,
        tenant.default_currency,
        bypass_min_topup=True,
    )
    if target_offer is not None:
        validate_manual_topup_offer_eligibility(
            tenant=tenant,
            student=student,
            target_offer=target_offer,
        )

    if not reference_id or not reference_id.strip():
        raise ValidationError("Reference ID cannot be empty.")

    clean_ref = reference_id.strip()
    external_id = build_manual_external_id(tenant.id, clean_ref)
    txhash = extract_txhash_from_reference(clean_ref)

    with transaction.atomic():
        existing_payment = Payment.objects.filter(external_id=external_id).first()
        if existing_payment is not None:
            if existing_payment.status == Payment.Status.COMPLETED:
                return existing_payment
            if txhash is not None and existing_payment.txhash is None:
                existing_payment.txhash = txhash
                existing_payment.save(update_fields=["txhash"])
            return mark_payment_successful(
                payment=existing_payment,
                target_offer=target_offer,
            )

        if target_offer is not None:
            matching_order = None
        else:
            # Look for matching active, unexpired pending WALLET_TOPUP Order with the same amount
            matching_order = (
                Order.objects.filter(
                    tenant=tenant,
                    student=student,
                    amount=amount,
                    order_purpose=Order.Purpose.WALLET_TOPUP,
                    status=Order.Status.PENDING,
                    expires_at__gt=timezone.now(),
                )
                .order_by("-created_at")
                .first()
            )

        raw_metadata = {
            "reference_id": clean_ref,
            "admin_user_id": admin_user.id,
            "admin_username": admin_user.username,
            "notes": notes,
        }
        if idempotency_key:
            raw_metadata["idempotency_key"] = idempotency_key
        if target_offer is not None:
            raw_metadata["target_offer_id"] = target_offer.id

        payment = Payment.objects.create(
            tenant=tenant,
            order=matching_order,
            claimed_by=student,
            provider="manual",
            external_id=external_id,
            txhash=txhash,
            gross_amount=amount,
            fee_amount=Decimal("0.00"),
            net_amount=amount,
            currency=tenant.default_currency,
            status=Payment.Status.INITIATED,
            raw_metadata=raw_metadata,
        )

        completed_payment = mark_payment_successful(
            payment=payment,
            raw_metadata=raw_metadata,
            target_offer=target_offer,
        )

        logger.info(
            "Manual top-up completed: payment_id=%s, tenant_id=%s, student_id=%s, amount=%s, admin_user_id=%s, external_id=%s",
            completed_payment.id,
            tenant.id,
            student.id,
            amount,
            admin_user.id,
            external_id,
            extra={
                "payment_id": completed_payment.id,
                "tenant_id": tenant.id,
                "student_id": student.id,
                "amount": str(amount),
                "admin_user_id": admin_user.id,
                "external_id": external_id,
            },
        )

        return completed_payment


def create_payout_request(
    *,
    tenant: "Tenant",
    student: "User",
    amount_gross: Decimal,
    destination: str,
    provider: str = "crypto_usdt",
    notes: str = "",
) -> Payout:
    """
    Creates a new Payout request for a student with status PENDING_CONFIRMATION.
    Validates amount > 0, non-frozen wallet, and available_balance >= amount_gross.
    Generates a 32-byte cryptographic token, stores its SHA-256 hash in confirmation_token_hash,
    sets confirmation_expires_at, and dispatches a transactional confirmation link email.
    Places NO hold on the student's wallet balance at this stage.
    """
    if not isinstance(amount_gross, Decimal) or amount_gross <= Decimal("0.00"):
        raise ValidationError("Payout amount must be a positive Decimal.")

    if not destination or not destination.strip():
        raise ValidationError("Destination address cannot be empty.")

    clean_destination = destination.strip()
    if len(clean_destination) > 128:
        raise ValidationError("Destination details must be 128 characters or fewer.")

    clean_notes = (notes or "").strip()[:500]

    wallet = get_or_create_wallet(
        tenant=tenant,
        user=student,
        currency=tenant.default_currency,
    )

    if wallet.is_frozen:
        raise WalletFrozenError(
            f"Wallet {wallet.pk} is frozen; cannot submit refund requests."
        )

    if wallet.available_balance < amount_gross:
        raise PayoutInsufficientBalanceError(
            f"Insufficient available balance ({wallet.available_balance}) for requested payout of {amount_gross}."
        )

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    confirmation_hours = getattr(settings, "PAYOUT_CONFIRMATION_HOURS", 24)
    now = timezone.now()
    expires_at = now + timedelta(hours=confirmation_hours)

    with transaction.atomic():
        payout = Payout.objects.create(
            tenant=tenant,
            student=student,
            provider=provider,
            destination=clean_destination,
            notes=clean_notes,
            amount_gross=amount_gross,
            fee_deducted=Decimal("0.00"),
            amount_net=amount_gross,
            confirmation_token_hash=token_hash,
            confirmation_expires_at=expires_at,
            status=Payout.Status.PENDING_CONFIRMATION,
        )

        # Attach raw token to in-memory instance for caller convenience
        payout.raw_token = raw_token

        import payments.tasks as payment_tasks

        transaction.on_commit(
            lambda pid=payout.id, tok=raw_token, hrs=confirmation_hours: payment_tasks.safe_send_payout_confirmation_email(
                pid, tok, hrs
            )
        )

    logger.info(
        "Payout request created: payout_id=%s tenant_id=%s student_id=%s amount=%s expires_at=%s",
        payout.id,
        tenant.id,
        student.id,
        amount_gross,
        expires_at,
    )

    return payout


def get_payout_by_raw_token(
    *,
    tenant: "Tenant",
    raw_token: str,
) -> Optional[Payout]:
    """Look up a tenant-scoped Payout by SHA-256 digest of the confirmation token."""
    if not raw_token:
        return None
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    payout = (
        Payout.objects.select_related("student", "tenant")
        .filter(tenant=tenant, confirmation_token_hash=token_hash)
        .first()
    )
    if payout is None or not payout.confirmation_token_hash:
        return None
    if not hmac.compare_digest(token_hash, payout.confirmation_token_hash):
        return None
    return payout


def inspect_payout_confirmation_state(
    *,
    tenant: "Tenant",
    payout: Optional[Payout],
    user: "User",
) -> dict:
    """
    Read-only inspection of a payout confirmation token for the GET preview page.
    Enforces student ownership when a matching payout exists and performs zero mutations.
    """
    if payout is None or payout.tenant_id != tenant.id:
        return {"state": "invalid", "payout": None}

    if payout.student_id != user.id:
        raise PermissionDenied(
            "You do not have permission to confirm this refund request."
        )

    if payout.status == Payout.Status.PENDING_CONFIRMATION:
        now = timezone.now()
        if payout.confirmation_expires_at and now > payout.confirmation_expires_at:
            return {"state": "expired", "payout": payout}

        wallet = Wallet.objects.filter(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        ).first()
        if wallet is not None and wallet.is_frozen:
            return {"state": "frozen", "payout": payout}

        available = wallet.available_balance if wallet is not None else Decimal("0.00")
        if available < payout.amount_gross:
            return {
                "state": "insufficient_balance",
                "payout": payout,
                "available_balance": available,
            }

        return {
            "state": "ready",
            "payout": payout,
            "available_balance": available,
        }

    if payout.status in (
        Payout.Status.REQUESTED,
        Payout.Status.PROCESSING,
        Payout.Status.COMPLETED,
    ):
        return {"state": "already_confirmed", "payout": payout}

    if payout.status == Payout.Status.EXPIRED:
        return {"state": "expired", "payout": payout}

    return {"state": "cancelled", "payout": payout}


def _notify_teacher_payout_requested(
    *,
    tenant_id: int,
    payout_id: int,
    student_id: int,
    amount_gross: Decimal,
    currency: str,
) -> None:
    """Create and broadcast an in-platform notification to the tenant's teacher."""
    from django.contrib.auth import get_user_model

    from accounts.models import Tenant as TenantModel

    tenant_obj = (
        TenantModel.objects.select_related("teacher_profile__user")
        .filter(pk=tenant_id)
        .first()
    )
    if tenant_obj is None:
        return
    teacher_profile = getattr(tenant_obj, "teacher_profile", None)
    teacher_user = getattr(teacher_profile, "user", None) if teacher_profile else None
    if teacher_user is None:
        return

    UserModel = get_user_model()
    student_user = UserModel.objects.filter(pk=student_id).first()
    student_name = (
        get_user_display_name(student_user)
        if student_user
        else f"Student #{student_id}"
    )

    create_and_send_notification(
        recipient=teacher_user,
        actor=student_user,
        event_type=Notification.EventType.PAYOUT_REQUESTED,
        level=Notification.Level.INFO,
        title="New Refund Request Ready for Review",
        message=(
            f"{student_name} confirmed a refund request of "
            f"${amount_gross:.2f} {currency} (Payout #{payout_id})."
        ),
        action_url=reverse("payments:teacher_finance"),
        metadata={
            "payout_id": payout_id,
            "student_id": student_id,
            "amount": f"{amount_gross:.2f}",
            "currency": currency,
        },
    )


def verify_and_reserve_payout(
    *,
    tenant: "Tenant",
    payout: Payout,
    raw_token: str,
) -> LedgerEntry:
    """
    Verifies a student's payout confirmation token and places a PAYOUT_HOLD on their wallet balance.
    Asserts status == PENDING_CONFIRMATION, validates SHA-256 token hash using hmac.compare_digest,
    and checks confirmation_expires_at.
    Acquires row-level locks under transaction.atomic() adhering to the consistent lock hierarchy:
    Wallet -> Payout.
    Re-checks that wallet is not frozen and available_balance >= payout.amount_gross.
    If available balance has dropped, commits CANCELLED status to the DB before raising
    PayoutInsufficientBalanceError.
    On success, transitions payout to REQUESTED, sets confirmation_used_at, appends a PAYOUT_HOLD
    ledger entry, and schedules a teacher review queue notification on commit.
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    if payout.status != Payout.Status.PENDING_CONFIRMATION:
        raise ValidationError(
            f"Payout {payout.pk} is in status '{payout.status}'; expected PENDING_CONFIRMATION."
        )

    if not payout.confirmation_token_hash:
        raise ValidationError("Payout has no confirmation token hash.")

    if not raw_token:
        raise ValidationError("Confirmation token cannot be empty.")

    computed_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(computed_hash, payout.confirmation_token_hash):
        raise ValidationError("Invalid payout confirmation token.")

    now = timezone.now()
    if payout.confirmation_expires_at and now > payout.confirmation_expires_at:
        raise ValidationError("Payout confirmation token has expired.")

    insufficient_balance = False
    entry = None

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status != Payout.Status.PENDING_CONFIRMATION:
            raise ValidationError(
                f"Payout {locked_payout.pk} is in status '{locked_payout.status}'; expected PENDING_CONFIRMATION."
            )

        if (
            locked_payout.confirmation_expires_at
            and timezone.now() > locked_payout.confirmation_expires_at
        ):
            raise ValidationError("Payout confirmation token has expired.")

        if locked_wallet.is_frozen:
            raise WalletFrozenError(
                f"Wallet {locked_wallet.pk} is frozen; cannot reserve payout funds."
            )

        if locked_wallet.available_balance < locked_payout.amount_gross:
            # Guardrail 1: Commit CANCELLED to the DB before raising the error
            locked_payout.status = Payout.Status.CANCELLED
            locked_payout.save(update_fields=["status"])
            insufficient_balance = True
        else:
            locked_wallet.reserved_balance += locked_payout.amount_gross
            locked_wallet.save(update_fields=["reserved_balance", "updated_at"])

            now = timezone.now()
            locked_payout.status = Payout.Status.REQUESTED
            locked_payout.confirmation_used_at = now
            locked_payout.save(update_fields=["status", "confirmation_used_at"])

            idempotency_key = f"tenant:{tenant.id}:payout:{locked_payout.id}:hold"
            entry = LedgerEntry.objects.create(
                tenant=tenant,
                wallet=locked_wallet,
                entry_type=LedgerEntry.EntryType.PAYOUT_HOLD,
                amount=locked_payout.amount_gross,
                settled_after=locked_wallet.settled_balance,
                reserved_after=locked_wallet.reserved_balance,
                package_after=locked_wallet.package_balance,
                idempotency_key=idempotency_key,
                reference_id=f"payout_{locked_payout.id}",
                description=f"Payout hold: payout #{locked_payout.id}",
            )

            transaction.on_commit(
                lambda tid=tenant.id, pid=locked_payout.id, sid=locked_payout.student_id, amt=locked_payout.amount_gross, cur=tenant.default_currency: _notify_teacher_payout_requested(
                    tenant_id=tid,
                    payout_id=pid,
                    student_id=sid,
                    amount_gross=amt,
                    currency=cur,
                )
            )

    # Sync memory instance
    payout.status = locked_payout.status
    payout.confirmation_used_at = locked_payout.confirmation_used_at
    wallet.reserved_balance = locked_wallet.reserved_balance

    if insufficient_balance:
        raise PayoutInsufficientBalanceError(
            f"Available balance ({locked_wallet.available_balance}) dropped below requested payout amount "
            f"({locked_payout.amount_gross}). Payout marked CANCELLED."
        )

    logger.info(
        "Payout verified and funds reserved: payout_id=%s tenant_id=%s student_id=%s amount=%s entry_id=%s",
        payout.id,
        tenant.id,
        payout.student_id,
        payout.amount_gross,
        entry.id,
    )

    return entry


def _execute_payout_hold_release(
    *,
    tenant: "Tenant",
    locked_wallet: Wallet,
    locked_payout: Payout,
    target_status: str,
    description: str,
) -> LedgerEntry:
    """
    Internal helper to decrement reserved_balance, update payout status, and append a PAYOUT_RELEASE entry.
    Caller must have acquired row locks on locked_wallet and locked_payout inside transaction.atomic().
    """
    if locked_wallet.reserved_balance < locked_payout.amount_gross:
        raise IntegrityError(
            f"Corrupt state: reserved balance ({locked_wallet.reserved_balance}) is less than payout hold ({locked_payout.amount_gross})."
        )

    locked_wallet.reserved_balance -= locked_payout.amount_gross
    locked_wallet.save(update_fields=["reserved_balance", "updated_at"])

    locked_payout.status = target_status
    locked_payout.save(update_fields=["status"])

    idempotency_key = f"tenant:{tenant.id}:payout:{locked_payout.id}:release"
    return LedgerEntry.objects.create(
        tenant=tenant,
        wallet=locked_wallet,
        entry_type=LedgerEntry.EntryType.PAYOUT_RELEASE,
        amount=locked_payout.amount_gross,
        settled_after=locked_wallet.settled_balance,
        reserved_after=locked_wallet.reserved_balance,
        package_after=locked_wallet.package_balance,
        idempotency_key=idempotency_key,
        reference_id=f"payout_{locked_payout.id}",
        description=description,
    )


def cancel_payout_request(
    *,
    tenant: "Tenant",
    payout: Payout,
    user: "User",
) -> LedgerEntry:
    """
    Cancels an active payout request and releases the held balance back to the student's available funds.
    Strictly permitted ONLY when payout.status == REQUESTED.
    Raises PayoutConflictError (HTTP 409) if status is PROCESSING, COMPLETED, CANCELLED, PENDING_CONFIRMATION, etc.
    Adheres to the consistent lock ordering: Wallet -> Payout under transaction.atomic().
    Emits an immutable PAYOUT_RELEASE ledger entry.
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    if (
        payout.student_id != user.id
        and not getattr(user, "is_staff", False)
        and not getattr(user, "is_superuser", False)
    ):
        raise PermissionDenied(
            "Only the requesting student or staff can cancel this payout."
        )

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status != Payout.Status.REQUESTED:
            raise PayoutConflictError(
                f"Cannot cancel payout in '{locked_payout.status}' status. "
                "Payout cancellation is strictly allowed only when status is 'REQUESTED'."
            )

        entry = _execute_payout_hold_release(
            tenant=tenant,
            locked_wallet=locked_wallet,
            locked_payout=locked_payout,
            target_status=Payout.Status.CANCELLED,
            description=f"Payout release via cancellation: payout #{locked_payout.id}",
        )

    # Sync memory instance
    payout.status = locked_payout.status
    wallet.reserved_balance = locked_wallet.reserved_balance

    logger.info(
        "Payout cancelled and hold released: payout_id=%s tenant_id=%s student_id=%s amount=%s entry_id=%s",
        payout.id,
        tenant.id,
        payout.student_id,
        payout.amount_gross,
        entry.id,
    )

    return entry


def cancel_student_payout_request(
    *,
    tenant: "Tenant",
    payout: Payout,
    user: "User",
) -> Payout:
    """
    Allows the owning student to cancel their own payout request while in
    PENDING_CONFIRMATION (transitions directly to CANCELLED with no ledger entry)
    or REQUESTED (releases PAYOUT_HOLD via _execute_payout_hold_release and transitions to CANCELLED).
    Raises PermissionDenied for non-owners and PayoutConflictError (HTTP 409) once PROCESSING or later.
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    if payout.student_id != user.id:
        raise PermissionDenied("Only the requesting student can cancel this payout.")

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status == Payout.Status.PENDING_CONFIRMATION:
            locked_payout.status = Payout.Status.CANCELLED
            locked_payout.save(update_fields=["status"])
            released_hold = False
        elif locked_payout.status == Payout.Status.REQUESTED:
            _execute_payout_hold_release(
                tenant=tenant,
                locked_wallet=locked_wallet,
                locked_payout=locked_payout,
                target_status=Payout.Status.CANCELLED,
                description=f"Payout release via cancellation: payout #{locked_payout.id}",
            )
            released_hold = True
        else:
            raise PayoutConflictError(
                f"Cannot cancel payout in '{locked_payout.status}' status. "
                "Cancellation is not allowed once processing has begun."
            )

    payout.status = locked_payout.status
    locked_payout.released_hold = released_hold
    wallet.reserved_balance = locked_wallet.reserved_balance

    logger.info(
        "Student cancelled payout request: payout_id=%s tenant_id=%s student_id=%s",
        payout.id,
        tenant.id,
        payout.student_id,
    )
    return locked_payout


DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR = (
    "A payout with this transaction hash / external reference already exists."
)


def has_duplicate_payout_external_ref(
    *,
    provider: str,
    external_ref: str,
    exclude_payout_id: Optional[int] = None,
) -> bool:
    """Return True if another Payout with the same provider already uses external_ref."""
    qs = Payout.objects.filter(provider=provider, external_ref=external_ref)
    if exclude_payout_id is not None:
        qs = qs.exclude(pk=exclude_payout_id)
    return qs.exists()


def _schedule_payout_status_email(
    *,
    payout_id: int,
    status: str,
    reason: str = "",
) -> None:
    """Schedule a non-blocking payout status email on transaction commit."""
    import payments.tasks as payment_tasks

    transaction.on_commit(
        lambda pid=payout_id, st=status, r=reason: payment_tasks.safe_send_payout_status_email(
            pid, st, r
        )
    )


def mark_payout_processing(
    *,
    tenant: "Tenant",
    payout: Payout,
    admin_user: Optional["User"] = None,
) -> Payout:
    """
    Transitions a payout from REQUESTED to PROCESSING status.
    Acquires row-level locks under transaction.atomic() with consistent hierarchy: Wallet -> Payout.
    Once in PROCESSING, student cancellation is strictly prohibited (raises 409 Conflict).
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status != Payout.Status.REQUESTED:
            raise PayoutConflictError(
                f"Cannot mark payout as processing: status is '{locked_payout.status}', expected 'REQUESTED'."
            )

        now = timezone.now()
        locked_payout.status = Payout.Status.PROCESSING
        locked_payout.processed_at = now
        locked_payout.save(update_fields=["status", "processed_at"])

        _schedule_payout_status_email(
            payout_id=locked_payout.id,
            status=Payout.Status.PROCESSING,
        )

    # Sync memory instance
    payout.status = locked_payout.status
    payout.processed_at = locked_payout.processed_at

    logger.info(
        "Payout marked processing: payout_id=%s tenant_id=%s admin_user_id=%s",
        payout.id,
        tenant.id,
        getattr(admin_user, "id", None),
    )

    return locked_payout


def settle_payout(
    *,
    tenant: "Tenant",
    payout: Payout,
    external_ref: str,
    admin_user: Optional["User"] = None,
) -> LedgerEntry:
    """
    Finalizes a payout by transitioning status from PROCESSING to COMPLETED, recording the external_ref,
    and decrementing both settled_balance and reserved_balance on the student's wallet via a PAYOUT_SETTLE entry.
    Acquires row-level locks under transaction.atomic() adhering to Wallet -> Payout lock hierarchy.
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    if not external_ref or not external_ref.strip():
        raise ValidationError("External reference cannot be empty.")

    clean_ref = external_ref.strip()

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status != Payout.Status.PROCESSING:
            raise PayoutConflictError(
                f"Cannot settle payout: status is '{locked_payout.status}', expected 'PROCESSING'."
            )

        if has_duplicate_payout_external_ref(
            provider=locked_payout.provider,
            external_ref=clean_ref,
            exclude_payout_id=locked_payout.pk,
        ):
            raise ValidationError(DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR)

        if locked_wallet.settled_balance < locked_payout.amount_gross:
            raise PayoutInsufficientBalanceError(
                f"Settled balance ({locked_wallet.settled_balance}) is less than payout amount ({locked_payout.amount_gross})."
            )
        if locked_wallet.reserved_balance < locked_payout.amount_gross:
            raise IntegrityError(
                f"Reserved balance ({locked_wallet.reserved_balance}) is less than payout hold ({locked_payout.amount_gross})."
            )

        locked_wallet.settled_balance -= locked_payout.amount_gross
        locked_wallet.reserved_balance -= locked_payout.amount_gross
        locked_wallet.save(
            update_fields=["settled_balance", "reserved_balance", "updated_at"]
        )

        locked_payout.status = Payout.Status.COMPLETED
        locked_payout.external_ref = clean_ref
        locked_payout.processed_at = timezone.now()
        locked_payout.save(update_fields=["status", "external_ref", "processed_at"])

        idempotency_key = f"tenant:{tenant.id}:payout:{locked_payout.id}:settle"
        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=LedgerEntry.EntryType.PAYOUT_SETTLE,
            amount=locked_payout.amount_gross,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=idempotency_key,
            reference_id=clean_ref,
            description=f"Payout settled: {clean_ref} for payout #{locked_payout.id}"[
                :255
            ],
        )

        _schedule_payout_status_email(
            payout_id=locked_payout.id,
            status=Payout.Status.COMPLETED,
        )

    # Sync memory instance
    payout.status = locked_payout.status
    payout.external_ref = locked_payout.external_ref
    payout.processed_at = locked_payout.processed_at
    wallet.settled_balance = locked_wallet.settled_balance
    wallet.reserved_balance = locked_wallet.reserved_balance

    logger.info(
        "Payout settled: payout_id=%s tenant_id=%s amount=%s external_ref=%s entry_id=%s",
        payout.id,
        tenant.id,
        payout.amount_gross,
        clean_ref,
        entry.id,
    )

    return entry


def release_payout(
    *,
    tenant: "Tenant",
    payout: Payout,
    reason: str = "",
    admin_user: Optional["User"] = None,
) -> LedgerEntry:
    """
    Rejects a payout from REQUESTED or PROCESSING status, transitioning it to REJECTED and releasing
    the held balance back to the student's available funds via a PAYOUT_RELEASE ledger entry.
    Acquires row-level locks under transaction.atomic() adhering to Wallet -> Payout lock hierarchy.
    """
    if payout.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Payout {payout.pk} does not belong to tenant {tenant.pk}."
        )

    clean_reason = reason.strip()

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=payout.student,
            currency=tenant.default_currency,
        )
        # Consistent lock order: Wallet -> Payout
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
        locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)

        if locked_payout.status not in (
            Payout.Status.REQUESTED,
            Payout.Status.PROCESSING,
        ):
            raise PayoutConflictError(
                f"Cannot release payout in '{locked_payout.status}' status. "
                "Only payouts in 'REQUESTED' or 'PROCESSING' status can be rejected/released."
            )

        entry_description = (
            f"Payout rejected ({clean_reason}): payout #{locked_payout.id}"[:255]
            if clean_reason
            else f"Payout rejected: payout #{locked_payout.id}"
        )
        entry = _execute_payout_hold_release(
            tenant=tenant,
            locked_wallet=locked_wallet,
            locked_payout=locked_payout,
            target_status=Payout.Status.REJECTED,
            description=entry_description,
        )

        locked_payout.processed_at = timezone.now()
        locked_payout.save(update_fields=["processed_at"])

        _schedule_payout_status_email(
            payout_id=locked_payout.id,
            status=Payout.Status.REJECTED,
            reason=clean_reason,
        )

    # Sync memory instance
    payout.status = locked_payout.status
    payout.processed_at = locked_payout.processed_at
    wallet.reserved_balance = locked_wallet.reserved_balance

    logger.info(
        "Payout released/rejected: payout_id=%s tenant_id=%s student_id=%s amount=%s reason=%s entry_id=%s",
        payout.id,
        tenant.id,
        payout.student_id,
        payout.amount_gross,
        clean_reason,
        entry.id,
    )

    return entry


FORMULA_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MANUAL_PREFIX_RE = re.compile(r"^tenant_\d+:manual_")
_MANUAL_TOPUP_DESC_RE = re.compile(r"^Manual top-up:\s*tenant_\d+:manual_")
_CRYPTO_DEPOSIT_DESC_RE = re.compile(r"^BEP-20 USDT deposit:\s*", re.IGNORECASE)
_REJECT_DESC_RE = re.compile(r"^Payout rejected \((.+)\): payout #\d+$")


def extract_payout_rejection_reason(description: str) -> str:
    match = _REJECT_DESC_RE.match(description or "")
    return match.group(1) if match else ""


def attach_payout_display_fields(
    payouts: list[Payout],
    tenant: "Tenant",
    viewer_tz: ZoneInfo,
    *,
    include_rejection_reasons: bool = False,
) -> None:
    """Attach student display name, localized timestamps, and optional rejection reasons."""
    reasons_by_payout_ref: dict[str, str] = {}
    if include_rejection_reasons:
        rejected_refs = [
            f"payout_{p.id}" for p in payouts if p.status == Payout.Status.REJECTED
        ]
        if rejected_refs:
            for entry in LedgerEntry.objects.filter(
                tenant=tenant,
                entry_type=LedgerEntry.EntryType.PAYOUT_RELEASE,
                reference_id__in=rejected_refs,
            ).only("reference_id", "description"):
                reason = extract_payout_rejection_reason(entry.description)
                if reason:
                    reasons_by_payout_ref[entry.reference_id] = reason

    for payout in payouts:
        payout.student_display_name = get_user_display_name(payout.student)
        payout.local_requested_at = to_viewer_local(
            payout.confirmation_used_at or payout.created_at, viewer_tz
        )
        payout.local_created_at = to_viewer_local(payout.created_at, viewer_tz)
        payout.local_processed_at = to_viewer_local(payout.processed_at, viewer_tz)
        payout.rejection_reason = reasons_by_payout_ref.get(f"payout_{payout.id}", "")


def get_student_payouts_for_display(
    tenant: Optional["Tenant"],
    student: "User",
    viewer_tz: ZoneInfo,
    *,
    limit: int = 20,
) -> list[Payout]:
    """Return recent Payout records for a student with display timestamps and rejection reasons."""
    if tenant is None:
        return []
    payouts = list(
        Payout.objects.filter(tenant=tenant, student=student)
        .select_related("student", "tenant")
        .order_by("-created_at", "-id")[:limit]
    )
    attach_payout_display_fields(
        payouts,
        tenant,
        viewer_tz,
        include_rejection_reasons=True,
    )
    return payouts


ACTIVE_STUDENT_PAYOUT_STATUSES = frozenset(
    {
        Payout.Status.PENDING_CONFIRMATION,
        Payout.Status.REQUESTED,
        Payout.Status.PROCESSING,
    }
)


def split_student_payouts_for_display(
    payouts: list[Payout],
) -> tuple[list[Payout], list[Payout]]:
    """Split student payouts into active open requests and historical records."""
    active: list[Payout] = []
    past: list[Payout] = []
    for payout in payouts:
        if payout.status in ACTIVE_STUDENT_PAYOUT_STATUSES:
            active.append(payout)
        else:
            past.append(payout)
    return active, past


def get_student_payout_sections(
    tenant: Optional["Tenant"],
    student: "User",
    viewer_tz: ZoneInfo,
    *,
    limit: int = 20,
) -> tuple[list[Payout], list[Payout]]:
    """Return active and historical student Payout lists ready for template rendering."""
    return split_student_payouts_for_display(
        get_student_payouts_for_display(tenant, student, viewer_tz, limit=limit)
    )


def get_user_display_name(user) -> str:
    """Return full name if present, otherwise username."""
    return user.get_full_name() or user.username


def to_viewer_local(dt: Optional[datetime], viewer_tz: ZoneInfo) -> Optional[datetime]:
    """Convert an aware datetime to naive local time in viewer_tz for template/CSV display."""
    if dt is None:
        return None
    return timezone.localtime(dt, viewer_tz).replace(tzinfo=None)


def strip_manual_prefix(reference_id: str) -> str:
    return _MANUAL_PREFIX_RE.sub("", reference_id or "")


def attach_ledger_display_fields(
    entries: list[LedgerEntry], tenant: "Tenant", viewer_tz: ZoneInfo
) -> None:
    """Attach localized timestamps, student names, stripped references, and manual notes."""
    payment_refs = [
        e.reference_id
        for e in entries
        if _MANUAL_PREFIX_RE.match(e.reference_id or "")
        or (e.reference_id or "").startswith("bsc_usdt:")
    ]
    notes_by_external_id: dict[str, str] = {}
    txhash_by_external_id: dict[str, str] = {}
    if payment_refs:
        for payment in Payment.objects.filter(
            tenant=tenant,
            external_id__in=payment_refs,
        ).only("external_id", "provider", "txhash", "raw_metadata"):
            note = extract_payment_notes(payment)
            if note:
                notes_by_external_id[payment.external_id] = note
            if payment.txhash:
                txhash_by_external_id[payment.external_id] = payment.txhash

    for entry in entries:
        entry.local_created_at = to_viewer_local(entry.created_at, viewer_tz)
        entry.student_display_name = get_user_display_name(entry.wallet.user)
        ref = entry.reference_id or ""
        if ref.startswith("bsc_usdt:"):
            entry.display_reference = (
                txhash_by_external_id.get(ref)
                or extract_txhash_from_reference(ref)
                or ref
            )
        else:
            entry.display_reference = strip_manual_prefix(ref)

        custom_note = notes_by_external_id.get(ref)
        if custom_note:
            entry.display_description = custom_note
        elif _MANUAL_TOPUP_DESC_RE.match(entry.description or ""):
            entry.display_description = "Manual top-up"
        elif _CRYPTO_DEPOSIT_DESC_RE.match(entry.description or "") or ref.startswith(
            "bsc_usdt:"
        ):
            entry.display_description = "Wallet Deposit (BEP-20 USDT)"
        else:
            entry.display_description = entry.description


def sanitize_csv_cell(value: object) -> str:
    """
    Sanitize a CSV cell value against spreadsheet formula injection by prepending a
    single quote to any value beginning with '=', '+', '-', '@', '\\t', or '\\r'.
    """
    if value is None:
        return ""
    text = str(value)
    if text.startswith(FORMULA_INJECTION_PREFIXES):
        return f"'{text}"
    return text


def build_tenant_ledger_csv(tenant: "Tenant", viewer_tz: ZoneInfo) -> str:
    """
    Export all immutable ledger entries for a tenant as a formula-sanitized CSV string.
    """
    entries = list(
        LedgerEntry.objects.filter(tenant=tenant)
        .select_related("wallet", "wallet__user")
        .order_by("-created_at", "-id")
    )
    attach_ledger_display_fields(entries, tenant, viewer_tz)

    headers = [
        "Entry ID",
        "Timestamp",
        "Student",
        "Student Email",
        "Entry Type",
        "Currency",
        "Amount",
        "Settled Balance After",
        "Reserved Balance After",
        "Reference",
        "Description",
        "Idempotency Key",
    ]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([sanitize_csv_cell(h) for h in headers])

    for entry in entries:
        timestamp_str = (
            entry.local_created_at.strftime("%Y-%m-%d %H:%M:%S")
            if entry.local_created_at
            else ""
        )
        row = [
            entry.id,
            timestamp_str,
            entry.student_display_name,
            entry.wallet.user.email or "",
            entry.entry_type,
            entry.wallet.currency,
            f"{entry.amount:.2f}",
            f"{entry.settled_after:.2f}",
            f"{entry.reserved_after:.2f}",
            entry.display_reference,
            entry.display_description,
            entry.idempotency_key,
        ]
        writer.writerow([sanitize_csv_cell(cell) for cell in row])

    return buffer.getvalue()


RECEIVING_ADDRESS_COOLDOWN_HOURS = 24
DEFAULT_RECEIVING_ADDRESS_PROVIDER = "crypto_usdt"


def lock_tenant_payment_addresses(
    *,
    tenant_id: int,
    provider: str = DEFAULT_RECEIVING_ADDRESS_PROVIDER,
) -> list[PaymentAddress]:
    """
    Acquire consistent row locks in Tenant -> PaymentAddress(id) order inside
    an active transaction.atomic() block.
    """
    from accounts.models import Tenant as TenantModel

    TenantModel.objects.select_for_update().get(pk=tenant_id)
    return list(
        PaymentAddress.objects.select_for_update()
        .filter(tenant_id=tenant_id, provider=provider)
        .order_by("id")
    )


def provision_tenant_receiving_address(
    *,
    tenant: "Tenant",
    raw_address: str,
    provider: str = DEFAULT_RECEIVING_ADDRESS_PROVIDER,
) -> PaymentAddress:
    """
    Validate, lock, and provision/schedule a tenant's receiving address.

    Enforces:
    1. Strict EIP-55 format and checksum validation (normalizes all-lower/upper to EIP-55).
    2. Global uniqueness across tenants and rejection of duplicate active/pending addresses.
    3. First-address rule: zero existing addresses for (tenant, provider) -> immediate ACTIVE.
    4. Subsequent updates: single PENDING_ACTIVATION invariant (retires any superseded pending
       address), reactivates retired rows with a fresh 24h cooldown, and dispatches a security
       alert email asynchronously via transaction.on_commit.
    """
    canonical_address = validate_bep20_address(raw_address)
    cooldown_hours = getattr(
        settings, "RECEIVING_ADDRESS_COOLDOWN_HOURS", RECEIVING_ADDRESS_COOLDOWN_HOURS
    )

    with transaction.atomic():
        existing_rows = lock_tenant_payment_addresses(
            tenant_id=tenant.pk,
            provider=provider,
        )

        if (
            PaymentAddress.objects.filter(provider=provider, address=canonical_address)
            .exclude(tenant=tenant)
            .exists()
        ):
            raise ValidationError(
                "This wallet address is already registered to another account."
            )

        active_row = next(
            (r for r in existing_rows if r.status == PaymentAddress.Status.ACTIVE),
            None,
        )
        if active_row is not None and active_row.address == canonical_address:
            raise ValidationError(
                "This address is already your active receiving address."
            )

        pending_rows = [
            r
            for r in existing_rows
            if r.status == PaymentAddress.Status.PENDING_ACTIVATION
        ]
        if any(r.address == canonical_address for r in pending_rows):
            raise ValidationError(
                "This address is already pending activation under the 24-hour cooldown."
            )

        now = timezone.now()

        # First-address provisioning rule: immediate activation with zero delay.
        if not existing_rows:
            address_obj = PaymentAddress.objects.create(
                tenant=tenant,
                provider=provider,
                address=canonical_address,
                status=PaymentAddress.Status.ACTIVE,
                activates_at=now,
            )
            logger.info(
                "Initial receiving address activated immediately: tenant_id=%s address_id=%s",
                tenant.id,
                address_obj.id,
            )
            return address_obj

        # Single pending change invariant: retire any prior pending change before staging the new one.
        for superseded in pending_rows:
            superseded.status = PaymentAddress.Status.RETIRED
            superseded.retired_at = now
            superseded.save(update_fields=["status", "retired_at"])

        activates_at = now + timedelta(hours=cooldown_hours)
        retired_match = next(
            (
                r
                for r in existing_rows
                if r.status == PaymentAddress.Status.RETIRED
                and r.address == canonical_address
            ),
            None,
        )
        if retired_match is not None:
            retired_match.status = PaymentAddress.Status.PENDING_ACTIVATION
            retired_match.activates_at = activates_at
            retired_match.retired_at = None
            retired_match.save(update_fields=["status", "activates_at", "retired_at"])
            target = retired_match
        else:
            target = PaymentAddress.objects.create(
                tenant=tenant,
                provider=provider,
                address=canonical_address,
                status=PaymentAddress.Status.PENDING_ACTIVATION,
                activates_at=activates_at,
            )

        import payments.tasks as payment_tasks

        transaction.on_commit(
            lambda addr_id=target.id: payment_tasks.safe_send_receiving_address_change_alert(
                addr_id
            )
        )

        logger.info(
            "Scheduled receiving address change with %sh cooldown: tenant_id=%s address_id=%s",
            cooldown_hours,
            tenant.id,
            target.id,
        )
        return target


def update_receiving_address(
    *,
    tenant: "Tenant",
    user: "User",
    raw_address: str,
    current_password: str,
    provider: str = DEFAULT_RECEIVING_ADDRESS_PROVIDER,
) -> PaymentAddress:
    """
    Configure or update a tenant's BEP-20 USDT receiving address from the teacher UI.

    Enforces teacher ownership and current-password re-authentication before delegating
    to `provision_tenant_receiving_address`.
    """
    if not user or not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Authentication is required.")

    teacher_profile = getattr(tenant, "teacher_profile", None)
    if teacher_profile is None or user.id != teacher_profile.user_id:
        raise PermissionDenied("Only the storefront teacher can update this address.")

    if not current_password or not user.check_password(current_password):
        raise PermissionDenied(
            "Incorrect password. Please enter your current password to confirm this change."
        )

    return provision_tenant_receiving_address(
        tenant=tenant,
        raw_address=raw_address,
        provider=provider,
    )


def validate_pr5c_prerequisites(tenant: Tenant) -> dict:
    """
    Validate Ticket 12, Ticket 13, and Ticket 18 (PR 5B) prerequisites prior to
    PR 5C production activation (`Tenant.payments_enabled = True`).

    Returns a dictionary containing `errors`, `terms_version`, `active_address`,
    `discrepancies`, and `unpaid_bookings_count`.
    """
    errors: list[str] = []
    configured_version = (getattr(settings, "TERMS_CURRENT_VERSION", "") or "").strip()
    doc_version: Optional[str] = None

    if not configured_version:
        errors.append("settings.TERMS_CURRENT_VERSION must be configured.")
    else:
        try:
            markdown_text = load_terms_markdown()
            doc_version = extract_terms_version(markdown_text)
        except (OSError, ValueError) as exc:
            errors.append(
                f"Legal Terms deliverable (docs/legal/terms-of-service.md) is invalid or missing: {exc}"
            )
        else:
            if doc_version != configured_version:
                errors.append(
                    f"Terms document version '{doc_version}' does not match "
                    f"settings.TERMS_CURRENT_VERSION '{configured_version}'."
                )

    active_address = get_active_crypto_receiving_address(tenant)
    if active_address is None:
        errors.append(
            f"Tenant {tenant.id} has no ACTIVE {DEFAULT_RECEIVING_ADDRESS_PROVIDER} PaymentAddress."
        )

    discrepancies = reconcile_wallet_balances(tenant=tenant)
    for item in discrepancies:
        errors.append(
            f"Reconciliation drift on Wallet #{item['wallet_id']}: "
            f"settled_delta={item['settled_discrepancy']}, "
            f"reserved_delta={item['reserved_discrepancy']}."
        )

    unpaid_bookings_count = Booking.objects.filter(
        teacher=tenant.teacher_profile,
        payment_status=Booking.PaymentStatus.UNPAID,
    ).count()

    return {
        "errors": errors,
        "terms_version": doc_version or configured_version,
        "active_address": (
            active_address.address if active_address is not None else None
        ),
        "discrepancies": discrepancies,
        "unpaid_bookings_count": unpaid_bookings_count,
    }


def enable_tenant_payments(*, tenant_id: int, confirm: bool = False) -> dict:
    """
    Execute PR 5C production activation for a tenant inside an atomic transaction
    with row-level locking (`Tenant.objects.select_for_update()`).

    - Validates Terms deliverable & version, active PaymentAddress, and zero wallet drift.
    - When `confirm=True`, converts any residual `UNPAID` bookings on the tenant to
      `LEGACY_EXTERNAL` and sets `Tenant.payments_enabled = True` idempotently.
    - When `confirm=False`, operates in read-only dry-run mode.
    """
    with transaction.atomic():
        locked_tenant = (
            Tenant.objects.select_for_update()
            .select_related("teacher_profile__user")
            .get(pk=tenant_id)
        )

        report = validate_pr5c_prerequisites(locked_tenant)
        if report["errors"]:
            raise ValidationError(report["errors"])

        already_enabled = bool(locked_tenant.payments_enabled)
        unpaid_qs = Booking.objects.filter(
            teacher=locked_tenant.teacher_profile,
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        unpaid_found = report["unpaid_bookings_count"]
        migrated_count = 0

        if confirm:
            if unpaid_found > 0:
                migrated_count = unpaid_qs.update(
                    payment_status=Booking.PaymentStatus.LEGACY_EXTERNAL
                )
            if not already_enabled:
                locked_tenant.payments_enabled = True
                locked_tenant.save(update_fields=["payments_enabled", "updated_at"])

            logger.info(
                "PR 5C tenant payments activation committed: tenant_id=%s "
                "already_enabled=%s migrated_unpaid_bookings=%s terms_version=%s",
                locked_tenant.id,
                already_enabled,
                migrated_count,
                report["terms_version"],
            )

        return {
            "tenant_id": locked_tenant.id,
            "tenant_name": locked_tenant.name,
            "terms_version": report["terms_version"],
            "active_address": report["active_address"],
            "unpaid_bookings_found": unpaid_found,
            "migrated_bookings_count": migrated_count,
            "already_enabled": already_enabled,
            "payments_enabled": locked_tenant.payments_enabled,
            "committed": confirm,
        }
