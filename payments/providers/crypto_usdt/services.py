import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Optional

import sentry_sdk
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from payments.exceptions import CryptoReviewConflictError, TopupOrderConflictError
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt.rpc import (
    BscRpcClient,
    BscRpcError,
    NodeHealth,
)
from payments.providers.crypto_usdt.verifier import (
    BscTransferVerifier,
    DecodedTransfer,
    ReceiptOutcome,
    ReceiptVerificationResult,
)
from payments.services import (
    DEFAULT_RECEIVING_ADDRESS_PROVIDER,
    lock_order_then_payment,
    mark_payment_successful,
    resolve_payment_student,
    schedule_topup_failed_notification,
    schedule_topup_needs_review_notification,
    schedule_topup_rejected_notification,
    schedule_topup_security_alert,
)
from payments.txhash import normalize_and_validate_txhash

if TYPE_CHECKING:
    from accounts.models import Tenant, User

logger = logging.getLogger(__name__)

CRYPTO_PROVIDER = DEFAULT_RECEIVING_ADDRESS_PROVIDER
NEUTRAL_TXID_REPLAY_ERROR = (
    "Unable to verify this transaction for your order. "
    "Please double-check your hash or contact support."
)
_PRE_ORDER_WINDOW_HOURS = 24


class ReviewReason(str, Enum):
    UNASSERTED = "unasserted"
    WRONG_TOKEN = "wrong_token"
    MULTIPLE_TRANSFERS = "multiple_transfers"
    RETIRED_ADDRESS = "retired_address"
    PRE_ORDER_DEPOSIT = "pre_order_deposit"
    EXPIRED_ORDER = "expired_order"
    LATE_DEPOSIT = "late_deposit"
    UNDERPAYMENT = "underpayment"
    OVERPAYMENT = "overpayment"
    BELOW_MINIMUM = "below_minimum"
    ABOVE_CEILING = "above_ceiling"
    FIRST_DEPOSIT = "first_deposit"
    AUTO_CREDIT_DISABLED = "auto_credit_disabled"
    RPC_VERIFICATION_PENDING = "rpc_verification_pending"
    VERIFIED_ON_CHAIN = "verified_on_chain"


class FailureReason(str, Enum):
    REVERTED_ON_CHAIN = "reverted_on_chain"
    WRONG_RECIPIENT = "wrong_recipient"
    BELOW_DUST_THRESHOLD = "below_dust_threshold"
    HISTORICAL_TRANSACTION = "historical_transaction"
    DUPLICATE_LOG_INDEX = "duplicate_log_index"
    TX_NOT_FOUND_ON_BSC = "tx_not_found_on_bsc"


@dataclass(frozen=True)
class _FailureCopy:
    title: str
    message: str


_FAILURE_SPECS: dict[FailureReason, _FailureCopy] = {
    FailureReason.TX_NOT_FOUND_ON_BSC: _FailureCopy(
        title="Transaction Not Found on BSC",
        message=(
            "Transaction was not found on BNB Smart Chain (BSC) after 10 minutes. "
            "Please verify your transaction hash and confirm you transferred BEP-20 USDT "
            "on BNB Smart Chain (not Ethereum, Tron, or another network), then submit a valid TXID."
        ),
    ),
    FailureReason.REVERTED_ON_CHAIN: _FailureCopy(
        title="TXID Verification Failed",
        message=(
            "This transaction reverted on-chain and failed. "
            "Please submit a new valid BEP-20 USDT transfer transaction hash."
        ),
    ),
    FailureReason.WRONG_RECIPIENT: _FailureCopy(
        title="TXID Verification Failed",
        message=(
            "No BEP-20 USDT transfer to this teacher's receiving address was found in this "
            "transaction. Please verify the recipient address and transaction hash."
        ),
    ),
    FailureReason.BELOW_DUST_THRESHOLD: _FailureCopy(
        title="TXID Verification Failed",
        message=(
            "Transfer amount is below the $1.00 minimum deposit threshold and cannot be credited."
        ),
    ),
    FailureReason.HISTORICAL_TRANSACTION: _FailureCopy(
        title="TXID Verification Failed",
        message=(
            "This transaction occurred before the eligible deposit window for this order."
        ),
    ),
    FailureReason.DUPLICATE_LOG_INDEX: _FailureCopy(
        title="TXID Verification Failed",
        message="All qualifying transfers in this transaction have already been processed.",
    ),
}
_DEFAULT_FAILURE_COPY = _FailureCopy(
    title="TXID Verification Failed",
    message="Transaction verification failed.",
)

_DEFAULT_NEEDS_REVIEW_MESSAGE = (
    "Your deposit has been verified on-chain and queued for teacher review."
)
_REVIEW_REASON_STUDENT_MESSAGES: dict[str, str] = {
    ReviewReason.RPC_VERIFICATION_PENDING.value: (
        "Blockchain verification is taking longer than expected. "
        "Your submission has been queued for teacher review."
    ),
    ReviewReason.FIRST_DEPOSIT.value: (
        "Your first crypto deposit has been verified on-chain and queued for teacher review."
    ),
    ReviewReason.UNDERPAYMENT.value: (
        "Your deposit was verified on-chain with a lower amount than your order and queued for teacher review."
    ),
    ReviewReason.OVERPAYMENT.value: (
        "Your deposit was verified on-chain with a higher amount than your order and queued for teacher review."
    ),
    ReviewReason.BELOW_MINIMUM.value: (
        "Your deposit is below the standard minimum top-up and has been queued for teacher review."
    ),
    ReviewReason.ABOVE_CEILING.value: (
        "Your deposit exceeds the automatic credit limit and has been queued for teacher review."
    ),
    ReviewReason.EXPIRED_ORDER.value: (
        "Your late deposit has been verified on-chain and queued for teacher review."
    ),
    ReviewReason.LATE_DEPOSIT.value: (
        "Your deposit arrived outside the order window and has been queued for teacher review."
    ),
    ReviewReason.PRE_ORDER_DEPOSIT.value: (
        "Your deposit occurred before this order was created and has been queued for teacher review."
    ),
    ReviewReason.WRONG_TOKEN.value: (
        "A non-USDT or native BNB transfer was detected and queued for teacher review."
    ),
    ReviewReason.MULTIPLE_TRANSFERS.value: (
        "Multiple transfers were detected in this transaction and queued for teacher review."
    ),
    ReviewReason.RETIRED_ADDRESS.value: (
        "Your deposit arrived at a retired receiving address and has been queued for teacher review."
    ),
    ReviewReason.AUTO_CREDIT_DISABLED.value: _DEFAULT_NEEDS_REVIEW_MESSAGE,
}


def get_user_safe_review_reason(payment: Payment) -> str:
    """Return the safe review_reason enum string for a NEEDS_REVIEW payment, or empty string."""
    if payment.status != Payment.Status.NEEDS_REVIEW:
        return ""
    meta = payment.raw_metadata if isinstance(payment.raw_metadata, dict) else {}
    return str(meta.get("review_reason") or "").strip()


def get_user_safe_payment_messages(payment: Payment) -> tuple[str, str]:
    """
    Return strictly user-safe (status_message, error_message) for a crypto_usdt Payment
    using curated copy only (never echoing raw RPC/internal errors).
    """
    meta = payment.raw_metadata if isinstance(payment.raw_metadata, dict) else {}

    if payment.status == Payment.Status.PENDING_VERIFICATION:
        return (
            "Verifying your transaction on BNB Smart Chain (BEP-20)...",
            "",
        )

    if payment.status == Payment.Status.COMPLETED:
        outcome = str(meta.get("fulfillment_outcome") or "").strip()
        if outcome == "package_activated":
            pkg_title = str(meta.get("student_package_title") or "lesson package")
            return (
                f"Deposit verified! Your {pkg_title} package is now active.",
                "",
            )
        if outcome == "package_fallback":
            return (
                f"Deposit verified! ${payment.net_amount:.2f} {payment.currency} has been credited to your available balance.",
                "",
            )
        return (
            f"Deposit verified! ${payment.net_amount:.2f} {payment.currency} has been credited to your wallet.",
            "",
        )

    if payment.status == Payment.Status.NEEDS_REVIEW:
        review_reason = str(meta.get("review_reason") or "").strip()
        msg = _REVIEW_REASON_STUDENT_MESSAGES.get(
            review_reason, _DEFAULT_NEEDS_REVIEW_MESSAGE
        )
        return (msg, "")

    if payment.status == Payment.Status.FAILED:
        raw_reason = str(meta.get("failure_reason") or "").strip()
        try:
            reason_enum = FailureReason(raw_reason)
            msg = _FAILURE_SPECS[reason_enum].message
        except (ValueError, KeyError):
            msg = (
                "Transaction verification failed. "
                "Please double-check your transaction hash and try again."
            )
        return (msg, msg)

    if payment.status == Payment.Status.REJECTED:
        rejection_reason = str(meta.get("rejection_reason") or "").strip()
        msg = (
            f"Your deposit review was rejected: {rejection_reason}"
            if rejection_reason
            else "Your deposit review was rejected."
        )
        return (msg, msg)

    return ("Payment verification initialized.", "")


@dataclass(frozen=True)
class TxidTaskOutcome:
    status_label: str
    should_retry: bool = False
    retry_countdown: int = 0


@dataclass(frozen=True)
class TxidSubmissionResult:
    payment: Payment
    created: bool = False
    idempotent_reuse: bool = False
    bound_unasserted: bool = False


@dataclass(frozen=True)
class VerificationRoutingResult:
    payment: Payment
    outcome: Optional[ReceiptOutcome]
    resolved: bool
    created_payments: tuple[Payment, ...] = ()
    already_resolved: bool = False


_TRANSIENT_RECEIPT_OUTCOMES = frozenset(
    {
        ReceiptOutcome.NOT_FOUND,
        ReceiptOutcome.UNFINALIZED,
        ReceiptOutcome.NODE_DIVERGENCE,
        ReceiptOutcome.RPC_UNAVAILABLE,
    }
)

_NON_AUTO_CREDITABLE_REASONS = frozenset(
    {
        ReviewReason.WRONG_TOKEN.value,
        ReviewReason.MULTIPLE_TRANSFERS.value,
        ReviewReason.RPC_VERIFICATION_PENDING.value,
    }
)


def _parse_iso_datetime(raw_value: object) -> Optional[datetime]:
    if isinstance(raw_value, datetime):
        parsed = raw_value
    elif isinstance(raw_value, str) and raw_value.strip():
        try:
            parsed = datetime.fromisoformat(raw_value.strip())
        except ValueError:
            return None
    else:
        return None
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, dt_timezone.utc)
    return parsed


def _get_crypto_account(tenant: "Tenant") -> Optional[TenantPaymentAccount]:
    return TenantPaymentAccount.objects.filter(
        tenant=tenant,
        provider=CRYPTO_PROVIDER,
    ).first()


def _is_crypto_ingestion_enabled(tenant: "Tenant") -> bool:
    account = _get_crypto_account(tenant)
    return bool(account and account.ingestion_enabled)


def _get_ingestion_enabled_at(tenant: "Tenant") -> Optional[datetime]:
    account = _get_crypto_account(tenant)
    if account is None:
        return None
    return _parse_iso_datetime((account.config or {}).get("ingestion_enabled_at"))


def _is_retired_recipient_address(
    *,
    tenant: "Tenant",
    to_address: Optional[str],
    meta: Optional[dict] = None,
) -> bool:
    if meta and meta.get("retired_address_deposit") is True:
        return True
    if not to_address:
        return False
    addr_obj = PaymentAddress.objects.filter(
        tenant=tenant,
        provider=CRYPTO_PROVIDER,
        address__iexact=to_address.strip(),
    ).first()
    return addr_obj is not None and addr_obj.status == PaymentAddress.Status.RETIRED


def _has_prior_completed_crypto_deposit(
    *,
    tenant: "Tenant",
    student: "User",
    exclude_payment_id: Optional[int] = None,
) -> bool:
    qs = Payment.objects.filter(
        tenant=tenant,
        provider=CRYPTO_PROVIDER,
        status=Payment.Status.COMPLETED,
    ).filter(Q(claimed_by=student) | Q(order__student=student))
    if exclude_payment_id is not None:
        qs = qs.exclude(pk=exclude_payment_id)
    return qs.exists()


def _evaluate_matched_usdt_review_reason(
    *,
    tenant: "Tenant",
    student: Optional["User"],
    order: Optional[Order],
    amount_usd: Decimal,
    block_time: Optional[datetime],
    to_address: Optional[str],
    meta: Optional[dict] = None,
    exclude_payment_id: Optional[int] = None,
) -> Optional[ReviewReason]:
    """
    Evaluate whether a verified single-log BEP-20 USDT transfer qualifies for
    automatic crediting. Returns None when auto-credit is permitted, or the
    specific ReviewReason when manual review is required.
    """
    if _is_retired_recipient_address(tenant=tenant, to_address=to_address, meta=meta):
        return ReviewReason.RETIRED_ADDRESS

    if order is None or student is None or block_time is None:
        return ReviewReason.UNASSERTED

    if block_time < order.created_at:
        return ReviewReason.PRE_ORDER_DEPOSIT

    if order.status == Order.Status.EXPIRED:
        return ReviewReason.EXPIRED_ORDER

    if order.status != Order.Status.PENDING or block_time > order.expires_at:
        return ReviewReason.LATE_DEPOSIT

    if amount_usd < order.amount:
        return ReviewReason.UNDERPAYMENT
    if amount_usd > order.amount:
        return ReviewReason.OVERPAYMENT

    if (
        order.order_purpose
        not in (
            Order.Purpose.PACKAGE_CHECKOUT,
            Order.Purpose.SINGLE_LESSON_TOPUP,
        )
        and amount_usd < tenant.min_topup_amount
    ):
        return ReviewReason.BELOW_MINIMUM

    ceiling = Decimal(str(getattr(settings, "CEILING_THRESHOLD", Decimal("150.00"))))
    if amount_usd > ceiling:
        return ReviewReason.ABOVE_CEILING

    if not _has_prior_completed_crypto_deposit(
        tenant=tenant,
        student=student,
        exclude_payment_id=exclude_payment_id,
    ):
        return ReviewReason.FIRST_DEPOSIT

    if not (
        bool(getattr(settings, "AUTO_CREDIT_ENABLED", False))
        and _is_crypto_ingestion_enabled(tenant)
    ):
        return ReviewReason.AUTO_CREDIT_DISABLED

    return None


def _emit_replay_sentry_warning(
    *,
    tenant: "Tenant",
    student: "User",
    order: Order,
    txhash: str,
) -> None:
    logger.warning(
        "Blocked duplicate/replayed TXID submission: tenant_id=%s student_id=%s order_id=%s txhash=%s",
        tenant.id,
        student.id,
        order.id,
        txhash,
    )
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("tenant_id", str(tenant.id))
        scope.set_tag("student_id", str(student.id))
        scope.set_tag("order_id", str(order.id))
        scope.set_context(
            "txid_anti_replay",
            {
                "tenant_id": tenant.id,
                "student_id": student.id,
                "order_id": order.id,
                "txhash": txhash,
            },
        )
        sentry_sdk.capture_message(
            (
                f"Blocked duplicate/replayed TXID submission on order #{order.id} "
                f"(tenant_id={tenant.id}, student_id={student.id}, txhash={txhash})"
            ),
            level="warning",
        )


def _increment_txid_attempts(locked_order: Order, order: Order) -> None:
    locked_order.txid_attempt_count += 1
    locked_order.save(update_fields=["txid_attempt_count"])
    order.txid_attempt_count = locked_order.txid_attempt_count


def _validate_order_ownership(
    *,
    locked_order: Order,
    tenant: "Tenant",
    student: "User",
) -> None:
    if locked_order.tenant_id != tenant.id:
        raise PermissionDenied("This top-up order does not belong to this workspace.")
    if locked_order.student_id != student.id:
        raise PermissionDenied(
            "You do not have permission to submit a transaction hash for this top-up order."
        )


def _validate_order_submission_window(
    *,
    locked_order: Order,
    now: datetime,
) -> None:
    max_days = int(getattr(settings, "TXID_SUBMISSION_MAX_DAYS", 7))
    late_cutoff = now - timedelta(days=max_days)

    if locked_order.status not in (Order.Status.PENDING, Order.Status.EXPIRED):
        raise TopupOrderConflictError(
            "Transaction hashes can only be submitted for pending or recently expired top-up orders."
        )
    if locked_order.expires_at < late_cutoff:
        raise TopupOrderConflictError(
            "This top-up order expired past the late submission window. Please start a new top-up."
        )


def _find_matching_active_payments(
    txhash: str,
    *,
    lock: bool = False,
    extra_external_id: Optional[str] = None,
) -> list[Payment]:
    manual_suffix = f":manual_{txhash}"
    query = Q(txhash=txhash) | (
        Q(provider="manual") & Q(external_id__iendswith=manual_suffix)
    )
    if extra_external_id:
        query = query | Q(external_id=extra_external_id)
    qs = Payment.objects.select_for_update() if lock else Payment.objects
    return list(qs.filter(query).exclude(status=Payment.Status.FAILED).order_by("id"))


def _select_unasserted_candidate(
    *,
    matching_payments: list[Payment],
    tenant: "Tenant",
    order_amount: Decimal,
) -> tuple[Optional[Payment], bool]:
    """
    Classify matching active rows into either a replay block or an unasserted
    NEEDS_REVIEW Payment candidate belonging to this tenant.
    Returns (candidate_or_none, is_replay_conflict).
    """
    if not matching_payments:
        return None, False

    if any(
        p.provider != CRYPTO_PROVIDER
        or p.tenant_id != tenant.id
        or p.status == Payment.Status.REJECTED
        for p in matching_payments
    ):
        return None, True

    unasserted = [
        p
        for p in matching_payments
        if p.status == Payment.Status.NEEDS_REVIEW
        and p.order_id is None
        and p.claimed_by_id is None
    ]
    if not unasserted:
        return None, True

    unasserted.sort(
        key=lambda p: (
            0 if p.net_amount == order_amount else 1,
            p.log_index is None,
            p.log_index or 0,
            p.id,
        )
    )
    return unasserted[0], False


def _bind_unasserted_payment(
    *,
    candidate: Payment,
    locked_order: Order,
    order: Order,
    tenant: "Tenant",
    student: "User",
    now: datetime,
) -> Optional[Payment]:
    """
    Lock Payment under already-held Order lock, assert unasserted invariants,
    bind order + claimed_by, and evaluate auto-credit if verified_at exists.
    Returns bound Payment or None if lost race to another transaction.
    """
    locked_payment = Payment.objects.select_for_update().get(pk=candidate.pk)
    if not (
        locked_payment.tenant_id == tenant.id
        and locked_payment.provider == CRYPTO_PROVIDER
        and locked_payment.status == Payment.Status.NEEDS_REVIEW
        and locked_payment.order_id is None
        and locked_payment.claimed_by_id is None
    ):
        return None

    meta = dict(locked_payment.raw_metadata or {})
    meta["was_unasserted"] = bool(meta.get("unasserted", True))
    meta["unasserted"] = False
    meta["unasserted_bound_at"] = now.isoformat()

    locked_payment.order = locked_order
    locked_payment.claimed_by = student
    locked_payment.raw_metadata = meta
    locked_payment.save(update_fields=["order", "claimed_by", "raw_metadata"])

    _increment_txid_attempts(locked_order, order)

    existing_reason = str(meta.get("review_reason") or "").strip()
    verified_at = meta.get("verified_at")
    block_time = _parse_iso_datetime(meta.get("block_time"))
    dust_threshold = Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))

    if (
        verified_at
        and existing_reason not in _NON_AUTO_CREDITABLE_REASONS
        and locked_payment.net_amount >= dust_threshold
    ):
        review_reason = _evaluate_matched_usdt_review_reason(
            tenant=tenant,
            student=student,
            order=locked_order,
            amount_usd=locked_payment.net_amount,
            block_time=block_time,
            to_address=meta.get("to_address"),
            meta=meta,
            exclude_payment_id=locked_payment.id,
        )
        if review_reason is None:
            return mark_payment_successful(payment=locked_payment)

        meta["review_reason"] = review_reason.value
        locked_payment.raw_metadata = meta
        locked_payment.save(update_fields=["raw_metadata"])

    schedule_topup_needs_review_notification(payment=locked_payment)
    return locked_payment


def _attempt_txid_registration(
    *,
    locked_order: Order,
    order: Order,
    tenant: "Tenant",
    student: "User",
    txhash: str,
    now: datetime,
) -> Optional[TxidSubmissionResult]:
    """
    Attempt registration or unasserted binding inside the Order-locked transaction.
    Returns TxidSubmissionResult on success, or None when cross-provider anti-replay
    rejects the submission.
    """
    matching_payments = _find_matching_active_payments(txhash)
    candidate, is_replay = _select_unasserted_candidate(
        matching_payments=matching_payments,
        tenant=tenant,
        order_amount=locked_order.amount,
    )

    if is_replay:
        return None

    if candidate is not None:
        bound_payment = _bind_unasserted_payment(
            candidate=candidate,
            locked_order=locked_order,
            order=order,
            tenant=tenant,
            student=student,
            now=now,
        )
        if bound_payment is None:
            return None
        return TxidSubmissionResult(
            payment=bound_payment,
            created=False,
            bound_unasserted=True,
        )

    try:
        with transaction.atomic():
            payment = Payment.objects.create(
                tenant=tenant,
                order=locked_order,
                claimed_by=student,
                provider=CRYPTO_PROVIDER,
                external_id=f"bsc_usdt:{txhash}:pending:{uuid.uuid4().hex}",
                txhash=txhash,
                log_index=None,
                gross_amount=Decimal("0.00"),
                fee_amount=Decimal("0.00"),
                net_amount=Decimal("0.00"),
                currency=locked_order.currency,
                status=Payment.Status.PENDING_VERIFICATION,
                raw_metadata={"submitted_at": now.isoformat()},
            )
    except IntegrityError:
        return None

    _increment_txid_attempts(locked_order, order)
    return TxidSubmissionResult(payment=payment, created=True)


def submit_txid_for_order(
    *,
    tenant: "Tenant",
    student: "User",
    order: Order,
    raw_txhash: str,
) -> TxidSubmissionResult:
    """
    Validate and register a student's TXID Submission on a Top-Up Order under
    Order.objects.select_for_update(), enforcing retry caps, same-order conflicts,
    idempotent re-submissions, cross-provider anti-replay, and unasserted binding.
    """
    txhash = normalize_and_validate_txhash(raw_txhash)
    now = timezone.now()
    replay_detected = False

    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(pk=order.pk)
        _validate_order_ownership(
            locked_order=locked_order,
            tenant=tenant,
            student=student,
        )

        if locked_order.status in (Order.Status.CANCELLED, Order.Status.REJECTED):
            raise TopupOrderConflictError(
                "Cancelled or declined top-up orders cannot accept transaction submissions."
            )

        # Check same-order/same-txhash non-FAILED idempotency BEFORE order window & retry cap.
        existing_same_order = (
            Payment.objects.filter(
                order=locked_order,
                provider=CRYPTO_PROVIDER,
                txhash=txhash,
            )
            .exclude(status=Payment.Status.FAILED)
            .order_by("id")
            .first()
        )
        if existing_same_order is not None:
            return TxidSubmissionResult(
                payment=existing_same_order,
                created=False,
                idempotent_reuse=True,
            )

        _validate_order_submission_window(locked_order=locked_order, now=now)

        if locked_order.claimed_at is not None:
            raise TopupOrderConflictError(
                "A manual deposit claim has already been submitted for this order."
            )

        has_conflicting_payment = (
            Payment.objects.filter(
                order=locked_order,
                status__in=[
                    Payment.Status.PENDING_VERIFICATION,
                    Payment.Status.NEEDS_REVIEW,
                    Payment.Status.COMPLETED,
                ],
            )
            .filter(Q(txhash__isnull=True) | ~Q(txhash=txhash))
            .exists()
        )
        if has_conflicting_payment:
            raise TopupOrderConflictError(
                "This top-up order already has an active or completed payment for a different transaction."
            )

        max_attempts = int(getattr(settings, "MAX_TXID_ATTEMPTS_PER_ORDER", 5))
        if locked_order.txid_attempt_count >= max_attempts:
            raise TopupOrderConflictError(
                "Maximum transaction verification attempts reached for this order."
            )

        result = _attempt_txid_registration(
            locked_order=locked_order,
            order=order,
            tenant=tenant,
            student=student,
            txhash=txhash,
            now=now,
        )
        if result is not None:
            if result.created:
                import payments.tasks as payment_tasks

                transaction.on_commit(
                    lambda pid=result.payment.id: payment_tasks.safe_enqueue_txid_verification(
                        pid
                    )
                )
            return result

        _increment_txid_attempts(locked_order, order)
        schedule_topup_security_alert(
            tenant=tenant,
            student=student,
            order=locked_order,
            txhash=txhash,
        )
        replay_detected = True

    if replay_detected:
        _emit_replay_sentry_warning(
            tenant=tenant,
            student=student,
            order=order,
            txhash=txhash,
        )
        raise ValidationError(NEUTRAL_TXID_REPLAY_ERROR)


def _collect_tenant_recipient_addresses(
    *,
    tenant: "Tenant",
    order: Optional[Order] = None,
) -> set[str]:
    addresses: set[str] = set(
        PaymentAddress.objects.filter(
            tenant=tenant,
            provider=CRYPTO_PROVIDER,
            status__in=[
                PaymentAddress.Status.ACTIVE,
                PaymentAddress.Status.PENDING_ACTIVATION,
                PaymentAddress.Status.RETIRED,
            ],
        ).values_list("address", flat=True)
    )
    if order is not None and isinstance(order.payment_instructions_snapshot, dict):
        for key in ("address", "receiving_address"):
            val = order.payment_instructions_snapshot.get(key)
            if isinstance(val, str) and val.strip():
                addresses.add(val.strip())
    return addresses


def _build_receipt_metadata(
    result: ReceiptVerificationResult, verified_at: datetime
) -> dict:
    meta: dict = {
        "verified_at": verified_at.isoformat(),
    }
    if result.block_number is not None:
        meta["block_number"] = result.block_number
    if result.block_hash:
        meta["block_hash"] = result.block_hash
    if result.block_time is not None:
        meta["block_time"] = result.block_time.isoformat()
    if result.safe_block is not None:
        meta["safe_block"] = result.safe_block
    if result.status is not None:
        meta["receipt_status"] = result.status
    return meta


def _mark_payment_failed_with_reason(
    *,
    locked_payment: Payment,
    failure_reason: FailureReason,
    extra_meta: dict,
) -> Payment:
    copy = _FAILURE_SPECS.get(failure_reason, _DEFAULT_FAILURE_COPY)
    meta = dict(locked_payment.raw_metadata or {})
    meta.update(extra_meta)
    meta["failure_reason"] = failure_reason.value
    meta["error_message"] = copy.message
    locked_payment.status = Payment.Status.FAILED
    locked_payment.raw_metadata = meta
    locked_payment.save(update_fields=["status", "raw_metadata"])
    schedule_topup_failed_notification(
        payment=locked_payment,
        failure_reason=failure_reason.value,
        title=copy.title,
        message=copy.message,
    )
    return locked_payment


def _route_wrong_token_payment(
    *,
    locked_payment: Payment,
    result: ReceiptVerificationResult,
    base_meta: dict,
) -> Payment:
    meta = dict(locked_payment.raw_metadata or {})
    meta.update(base_meta)
    meta["review_reason"] = ReviewReason.WRONG_TOKEN.value

    if (
        result.outcome == ReceiptOutcome.NATIVE_BNB
        and result.native_bnb_transfer is not None
    ):
        bnb = result.native_bnb_transfer
        meta.update(
            {
                "wrong_token_type": "native_bnb",
                "token_symbol": "BNB",
                "token_decimals": 18,
                "raw_amount": bnb.value_wei,
                "from_address": bnb.from_address,
                "to_address": bnb.to_address,
            }
        )
    elif result.non_usdt_transfers:
        first = result.non_usdt_transfers[0]
        meta.update(
            {
                "wrong_token_type": "erc20",
                "token_contract": first.contract_address,
                "raw_amount": first.raw_amount,
                "from_address": first.from_address,
                "to_address": first.to_address,
                "non_usdt_transfers": [
                    {
                        "log_index": t.log_index,
                        "contract_address": t.contract_address,
                        "from_address": t.from_address,
                        "to_address": t.to_address,
                        "raw_amount": t.raw_amount,
                    }
                    for t in result.non_usdt_transfers
                ],
            }
        )

    locked_payment.external_id = f"bsc_usdt:{locked_payment.txhash}:wrong_token"
    locked_payment.log_index = None
    locked_payment.gross_amount = Decimal("0.00")
    locked_payment.fee_amount = Decimal("0.00")
    locked_payment.net_amount = Decimal("0.00")
    locked_payment.status = Payment.Status.NEEDS_REVIEW
    locked_payment.raw_metadata = meta
    locked_payment.save(
        update_fields=[
            "external_id",
            "log_index",
            "gross_amount",
            "fee_amount",
            "net_amount",
            "status",
            "raw_metadata",
        ]
    )
    schedule_topup_needs_review_notification(payment=locked_payment)
    return locked_payment


def _build_transfer_metadata(
    *,
    tenant: "Tenant",
    transfer: DecodedTransfer,
    base_meta: dict,
    review_reason: Optional[ReviewReason],
    unasserted: bool = False,
    is_retired: Optional[bool] = None,
) -> dict:
    retired = (
        is_retired
        if is_retired is not None
        else _is_retired_recipient_address(
            tenant=tenant, to_address=transfer.to_address
        )
    )
    meta = dict(base_meta)
    meta.update(transfer.raw_metadata)
    meta.update(
        {
            "from_address": transfer.from_address,
            "to_address": transfer.to_address,
            "retired_address_deposit": retired,
        }
    )
    if review_reason is not None:
        meta["review_reason"] = review_reason.value
    if unasserted:
        meta["unasserted"] = True
    return meta


def create_needs_review_crypto_payment(
    *,
    tenant: "Tenant",
    txhash: str,
    log_index: int,
    amount_usd: Decimal,
    raw_metadata: dict,
    currency: Optional[str] = None,
    notify: bool = True,
) -> Payment:
    """
    Create an unasserted NEEDS_REVIEW crypto_usdt Payment and optionally
    schedule the teacher NEEDS_REVIEW notification.
    """
    meta = dict(raw_metadata)
    if notify and meta.get("unasserted") and not meta.get("unasserted_alert_sent_at"):
        meta["unasserted_alert_sent_at"] = timezone.now().isoformat()

    created_payment = Payment.objects.create(
        tenant=tenant,
        order=None,
        claimed_by=None,
        provider=CRYPTO_PROVIDER,
        external_id=f"bsc_usdt:{txhash}:{log_index}",
        txhash=txhash,
        log_index=log_index,
        gross_amount=amount_usd,
        fee_amount=Decimal("0.00"),
        net_amount=amount_usd,
        currency=currency or tenant.default_currency,
        status=Payment.Status.NEEDS_REVIEW,
        raw_metadata=meta,
    )
    if notify:
        schedule_topup_needs_review_notification(payment=created_payment)
    return created_payment


def _route_multiple_usdt_logs(
    *,
    locked_payment: Payment,
    locked_order: Optional[Order],
    result: ReceiptVerificationResult,
    base_meta: dict,
    dust_threshold: Decimal,
) -> tuple[Payment, tuple[Payment, ...]]:
    qualifying = [
        t
        for t in result.transfers
        if t.amount_usd is not None and t.amount_usd >= dust_threshold
    ]
    if not qualifying:
        _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.BELOW_DUST_THRESHOLD,
            extra_meta=base_meta,
        )
        return locked_payment, ()

    txhash = locked_payment.txhash
    existing_log_indices = set(
        Payment.objects.select_for_update()
        .filter(
            provider=CRYPTO_PROVIDER,
            txhash=txhash,
            log_index__in=[t.log_index for t in qualifying],
        )
        .exclude(status=Payment.Status.FAILED)
        .values_list("log_index", flat=True)
    )
    available_logs = [t for t in qualifying if t.log_index not in existing_log_indices]
    if not available_logs:
        _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.DUPLICATE_LOG_INDEX,
            extra_meta=base_meta,
        )
        return locked_payment, ()

    target_amount = locked_order.amount if locked_order is not None else None
    available_logs.sort(
        key=lambda t: (
            0 if (target_amount is not None and t.amount_usd == target_amount) else 1,
            t.log_index,
        )
    )
    primary_transfer = available_logs[0]

    primary_meta = dict(locked_payment.raw_metadata or {})
    primary_meta.update(
        _build_transfer_metadata(
            tenant=locked_payment.tenant,
            transfer=primary_transfer,
            base_meta=base_meta,
            review_reason=ReviewReason.MULTIPLE_TRANSFERS,
        )
    )
    primary_meta["batch_log_count"] = len(result.transfers)

    locked_payment.external_id = f"bsc_usdt:{txhash}:{primary_transfer.log_index}"
    locked_payment.log_index = primary_transfer.log_index
    locked_payment.gross_amount = primary_transfer.amount_usd
    locked_payment.fee_amount = Decimal("0.00")
    locked_payment.net_amount = primary_transfer.amount_usd
    locked_payment.status = Payment.Status.NEEDS_REVIEW
    locked_payment.raw_metadata = primary_meta
    locked_payment.save(
        update_fields=[
            "external_id",
            "log_index",
            "gross_amount",
            "fee_amount",
            "net_amount",
            "status",
            "raw_metadata",
        ]
    )
    schedule_topup_needs_review_notification(payment=locked_payment)

    extra_created: list[Payment] = []
    for extra_transfer in available_logs[1:]:
        extra_meta = _build_transfer_metadata(
            tenant=locked_payment.tenant,
            transfer=extra_transfer,
            base_meta=base_meta,
            review_reason=ReviewReason.MULTIPLE_TRANSFERS,
            unasserted=True,
        )
        extra_meta["batch_log_count"] = len(result.transfers)
        extra_payment = create_needs_review_crypto_payment(
            tenant=locked_payment.tenant,
            txhash=txhash,
            log_index=extra_transfer.log_index,
            amount_usd=extra_transfer.amount_usd,
            currency=locked_payment.currency,
            raw_metadata=extra_meta,
        )
        extra_created.append(extra_payment)

    return locked_payment, tuple(extra_created)


def _is_historical_transaction(
    *,
    tenant: "Tenant",
    order: Optional[Order],
    block_time: Optional[datetime],
) -> bool:
    if block_time is None:
        return False
    ingestion_enabled_at = _get_ingestion_enabled_at(tenant)
    if ingestion_enabled_at is not None and block_time < ingestion_enabled_at:
        return True
    if order is not None:
        pre_order_floor = order.created_at - timedelta(hours=_PRE_ORDER_WINDOW_HOURS)
        if block_time < pre_order_floor:
            return True
    return False


def _route_single_matched_usdt(
    *,
    locked_payment: Payment,
    locked_order: Optional[Order],
    result: ReceiptVerificationResult,
    base_meta: dict,
    dust_threshold: Decimal,
) -> Payment:
    transfer = result.transfers[0]
    amount_usd = transfer.amount_usd
    if amount_usd is None or amount_usd < dust_threshold:
        extra = dict(base_meta)
        extra.update(transfer.raw_metadata)
        extra["amount_usd"] = str(amount_usd) if amount_usd is not None else "0.00"
        return _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.BELOW_DUST_THRESHOLD,
            extra_meta=extra,
        )

    if _is_historical_transaction(
        tenant=locked_payment.tenant,
        order=locked_order,
        block_time=result.block_time,
    ):
        extra = dict(base_meta)
        extra.update(transfer.raw_metadata)
        return _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.HISTORICAL_TRANSACTION,
            extra_meta=extra,
        )

    student = (
        locked_order.student
        if locked_order is not None
        else resolve_payment_student(locked_payment)
    )
    review_reason = _evaluate_matched_usdt_review_reason(
        tenant=locked_payment.tenant,
        student=student,
        order=locked_order,
        amount_usd=amount_usd,
        block_time=result.block_time,
        to_address=transfer.to_address,
        exclude_payment_id=locked_payment.id,
    )

    meta = dict(locked_payment.raw_metadata or {})
    meta.update(
        _build_transfer_metadata(
            tenant=locked_payment.tenant,
            transfer=transfer,
            base_meta=base_meta,
            review_reason=review_reason,
        )
    )
    if review_reason is None:
        meta.pop("review_reason", None)

    locked_payment.external_id = (
        f"bsc_usdt:{locked_payment.txhash}:{transfer.log_index}"
    )
    locked_payment.log_index = transfer.log_index
    locked_payment.gross_amount = amount_usd
    locked_payment.fee_amount = Decimal("0.00")
    locked_payment.net_amount = amount_usd
    locked_payment.raw_metadata = meta

    if review_reason is None:
        locked_payment.save(
            update_fields=[
                "external_id",
                "log_index",
                "gross_amount",
                "fee_amount",
                "net_amount",
                "raw_metadata",
            ]
        )
        return mark_payment_successful(payment=locked_payment)

    locked_payment.status = Payment.Status.NEEDS_REVIEW
    locked_payment.save(
        update_fields=[
            "external_id",
            "log_index",
            "gross_amount",
            "fee_amount",
            "net_amount",
            "status",
            "raw_metadata",
        ]
    )
    schedule_topup_needs_review_notification(payment=locked_payment)
    return locked_payment


def verify_crypto_payment(
    *,
    payment: Payment,
    verifier: Optional[BscTransferVerifier] = None,
) -> VerificationRoutingResult:
    """
    Execute dual-node BSC verification outside any database lock, then acquire locks
    strictly in Order -> Payment -> Wallet order, re-assert PENDING_VERIFICATION,
    and route the Payment according to verified on-chain outcome and auto-credit gates.
    """
    current = Payment.objects.select_related("tenant", "order", "claimed_by").get(
        pk=payment.pk
    )
    if current.provider != CRYPTO_PROVIDER:
        raise ValidationError(
            "verify_crypto_payment only supports crypto_usdt payments."
        )
    if current.status != Payment.Status.PENDING_VERIFICATION:
        return VerificationRoutingResult(
            payment=current,
            outcome=None,
            resolved=False,
            already_resolved=True,
        )
    if not current.txhash:
        raise ValidationError("Payment has no txhash to verify.")

    recipient_addresses = _collect_tenant_recipient_addresses(
        tenant=current.tenant,
        order=current.order,
    )
    active_verifier = verifier if verifier is not None else BscTransferVerifier()
    result = active_verifier.verify_transaction(
        txhash=current.txhash,
        recipient_addresses=recipient_addresses,
    )

    if result.outcome in _TRANSIENT_RECEIPT_OUTCOMES:
        return VerificationRoutingResult(
            payment=current,
            outcome=result.outcome,
            resolved=False,
        )

    now = timezone.now()
    base_meta = _build_receipt_metadata(result, now)
    dust_threshold = Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))

    with transaction.atomic():
        locked_order, locked_payment = lock_order_then_payment(
            payment=current,
            initial_order_id=current.order_id,
        )

        if locked_payment.status != Payment.Status.PENDING_VERIFICATION:
            return VerificationRoutingResult(
                payment=locked_payment,
                outcome=result.outcome,
                resolved=False,
                already_resolved=True,
            )

        created_payments: tuple[Payment, ...] = ()
        if result.outcome in (ReceiptOutcome.REVERTED, ReceiptOutcome.WRONG_RECIPIENT):
            failure_reason = (
                FailureReason.REVERTED_ON_CHAIN
                if result.outcome == ReceiptOutcome.REVERTED
                else FailureReason.WRONG_RECIPIENT
            )
            _mark_payment_failed_with_reason(
                locked_payment=locked_payment,
                failure_reason=failure_reason,
                extra_meta=base_meta,
            )
        elif result.outcome in (ReceiptOutcome.NATIVE_BNB, ReceiptOutcome.WRONG_TOKEN):
            _route_wrong_token_payment(
                locked_payment=locked_payment,
                result=result,
                base_meta=base_meta,
            )
        elif result.outcome == ReceiptOutcome.MULTIPLE_USDT_LOGS:
            locked_payment, created_payments = _route_multiple_usdt_logs(
                locked_payment=locked_payment,
                locked_order=locked_order,
                result=result,
                base_meta=base_meta,
                dust_threshold=dust_threshold,
            )
        elif result.outcome == ReceiptOutcome.MATCHED_USDT:
            locked_payment = _route_single_matched_usdt(
                locked_payment=locked_payment,
                locked_order=locked_order,
                result=result,
                base_meta=base_meta,
                dust_threshold=dust_threshold,
            )
        else:
            return VerificationRoutingResult(
                payment=locked_payment,
                outcome=result.outcome,
                resolved=False,
            )

        payment.status = locked_payment.status
        payment.external_id = locked_payment.external_id
        payment.log_index = locked_payment.log_index
        payment.gross_amount = locked_payment.gross_amount
        payment.net_amount = locked_payment.net_amount
        payment.raw_metadata = locked_payment.raw_metadata
        payment.completed_at = locked_payment.completed_at

        return VerificationRoutingResult(
            payment=locked_payment,
            outcome=result.outcome,
            resolved=True,
            created_payments=created_payments,
        )


def _transition_pending_timeout(
    *,
    payment: Payment,
    target_status_label: str,
    apply_fn,
) -> TxidTaskOutcome:
    """
    Acquire Order -> Payment locks, re-assert PENDING_VERIFICATION, and apply a
    timeout-driven state transition idempotently.
    """
    with transaction.atomic():
        _, locked_payment = lock_order_then_payment(
            payment=payment,
            initial_order_id=payment.order_id,
        )
        if locked_payment.status != Payment.Status.PENDING_VERIFICATION:
            return TxidTaskOutcome(
                status_label=f"already_{locked_payment.status.lower()}",
            )
        apply_fn(locked_payment)
    return TxidTaskOutcome(status_label=target_status_label)


def process_txid_verification(
    *,
    payment_id: int,
    retry_count: int = 0,
    verifier: Optional[BscTransferVerifier] = None,
    apply_timeout_escalation: bool = True,
) -> TxidTaskOutcome:
    """
    Execute one async verification step for a PENDING_VERIFICATION crypto_usdt
    Payment and apply separated timeout escalation policy for transient states.
    """
    payment = (
        Payment.objects.select_related("tenant", "order", "claimed_by")
        .filter(pk=payment_id)
        .first()
    )
    if payment is None:
        logger.warning(
            "Payment #%s not found; skipping TXID verification task.",
            payment_id,
        )
        return TxidTaskOutcome(status_label="missing")

    if payment.provider != CRYPTO_PROVIDER:
        logger.warning(
            "Payment #%s has provider=%s; skipping crypto TXID verification.",
            payment_id,
            payment.provider,
        )
        return TxidTaskOutcome(status_label="unsupported_provider")

    if payment.status != Payment.Status.PENDING_VERIFICATION:
        logger.info(
            "Payment #%s already in status=%s; skipping duplicate TXID verification.",
            payment_id,
            payment.status,
        )
        return TxidTaskOutcome(status_label=f"already_{payment.status.lower()}")

    routing = verify_crypto_payment(payment=payment, verifier=verifier)
    if routing.already_resolved:
        return TxidTaskOutcome(
            status_label=f"already_{routing.payment.status.lower()}",
        )
    if routing.resolved:
        return TxidTaskOutcome(
            status_label=routing.payment.status.lower(),
        )

    outcome = routing.outcome
    if not apply_timeout_escalation:
        return TxidTaskOutcome(
            status_label=(outcome.value if outcome else "pending").lower(),
        )

    current_time = timezone.now()
    elapsed = current_time - routing.payment.created_at

    if outcome == ReceiptOutcome.NOT_FOUND:
        missing_window = timedelta(
            minutes=int(getattr(settings, "TXID_MISSING_FAIL_MINUTES", 10))
        )
        if elapsed >= missing_window:
            return _transition_pending_timeout(
                payment=routing.payment,
                target_status_label="failed",
                apply_fn=lambda locked_payment: _mark_payment_failed_with_reason(
                    locked_payment=locked_payment,
                    failure_reason=FailureReason.TX_NOT_FOUND_ON_BSC,
                    extra_meta={
                        "failed_at": current_time.isoformat(),
                        "last_transient_outcome": ReceiptOutcome.NOT_FOUND.value,
                    },
                ),
            )

        countdown = min(30, 20 + min(retry_count, 2) * 5)
        return TxidTaskOutcome(
            status_label="retry_not_found",
            should_retry=True,
            retry_countdown=countdown,
        )

    if outcome in (
        ReceiptOutcome.UNFINALIZED,
        ReceiptOutcome.NODE_DIVERGENCE,
        ReceiptOutcome.RPC_UNAVAILABLE,
    ):
        outage_window = timedelta(
            minutes=int(getattr(settings, "TXID_RPC_OUTAGE_ESCALATION_MINUTES", 60))
        )
        if elapsed >= outage_window:

            def _escalate_to_needs_review(locked_payment: Payment) -> None:
                meta = dict(locked_payment.raw_metadata or {})
                meta["review_reason"] = ReviewReason.RPC_VERIFICATION_PENDING.value
                meta["verified_at"] = None
                meta["escalated_at"] = current_time.isoformat()
                meta["last_transient_outcome"] = outcome.value
                locked_payment.status = Payment.Status.NEEDS_REVIEW
                locked_payment.raw_metadata = meta
                locked_payment.save(update_fields=["status", "raw_metadata"])
                schedule_topup_needs_review_notification(payment=locked_payment)

            return _transition_pending_timeout(
                payment=routing.payment,
                target_status_label="needs_review",
                apply_fn=_escalate_to_needs_review,
            )

        if outcome == ReceiptOutcome.UNFINALIZED:
            countdown = 15
        else:
            countdown = min(60, 15 * (2 ** min(retry_count, 2)))
        return TxidTaskOutcome(
            status_label=f"retry_{outcome.value.lower()}",
            should_retry=True,
            retry_countdown=countdown,
        )

    return TxidTaskOutcome(
        status_label=(outcome.value if outcome else "pending").lower(),
    )


def _sync_payment_fields(target: Payment, source: Payment) -> None:
    target.status = source.status
    target.external_id = source.external_id
    target.log_index = source.log_index
    target.claimed_by_id = source.claimed_by_id
    target.claimed_by = source.claimed_by
    target.gross_amount = source.gross_amount
    target.fee_amount = source.fee_amount
    target.net_amount = source.net_amount
    target.reviewed_by_id = source.reviewed_by_id
    target.reviewed_by = source.reviewed_by
    target.reviewed_at = source.reviewed_at
    target.completed_at = source.completed_at
    target.raw_metadata = source.raw_metadata


def _lock_needs_review_payment(
    *,
    tenant: "Tenant",
    payment: Payment,
) -> tuple[Optional[Order], Payment, dict]:
    """
    Acquire row locks strictly in Order -> Payment order (or Payment only when
    order is None) and assert the payment belongs to tenant and is NEEDS_REVIEW.
    """
    try:
        locked_order, locked_payment = lock_order_then_payment(
            payment=payment,
            initial_order_id=payment.order_id,
        )
    except ValidationError as exc:
        if "Payment order linkage changed concurrently" in str(exc):
            raise CryptoReviewConflictError(
                "This deposit was concurrently claimed by a student order. Please refresh and try again."
            ) from exc
        raise
    if (
        locked_payment.tenant_id != tenant.id
        or locked_payment.provider != CRYPTO_PROVIDER
    ):
        raise CryptoReviewConflictError("Deposit does not belong to this workspace.")
    if locked_payment.status != Payment.Status.NEEDS_REVIEW:
        raise CryptoReviewConflictError(
            f"Deposit #{locked_payment.id} is no longer awaiting review "
            f"(current status: {locked_payment.get_status_display()})."
        )
    meta = dict(locked_payment.raw_metadata or {})
    return locked_order, locked_payment, meta


@dataclass(frozen=True)
class CryptoReviewCapabilities:
    review_reason: str
    is_verified: bool
    is_wrong_token: bool
    can_approve_1click: bool
    can_assign_student: bool
    can_manual_credit_wrong_token: bool
    can_reverify: bool
    can_manual_override: bool


def parse_payment_verified_at(payment: Payment) -> Optional[datetime]:
    """Parse raw_metadata['verified_at'] as a timezone-aware datetime, if present."""
    meta = payment.raw_metadata if isinstance(payment.raw_metadata, dict) else {}
    return _parse_iso_datetime(meta.get("verified_at"))


def get_crypto_review_capabilities(payment: Payment) -> CryptoReviewCapabilities:
    """Single source of truth for NEEDS_REVIEW triage capabilities on a crypto Payment."""
    meta = payment.raw_metadata if isinstance(payment.raw_metadata, dict) else {}
    review_reason = str(meta.get("review_reason") or "needs_review").strip()
    is_verified = bool(meta.get("verified_at"))
    is_wrong_token = review_reason == ReviewReason.WRONG_TOKEN.value
    has_positive_amount = payment.net_amount > Decimal("0.00")
    has_student = payment.claimed_by_id is not None

    return CryptoReviewCapabilities(
        review_reason=review_reason,
        is_verified=is_verified,
        is_wrong_token=is_wrong_token,
        can_approve_1click=(
            is_verified and not is_wrong_token and has_positive_amount and has_student
        ),
        can_assign_student=(
            is_verified
            and not is_wrong_token
            and has_positive_amount
            and not has_student
        ),
        can_manual_credit_wrong_token=is_wrong_token,
        can_reverify=(not is_verified) and bool(payment.txhash),
        can_manual_override=not is_verified,
    )


def _validate_active_student(student: Optional["User"]) -> "User":
    UserModel = get_user_model()
    if student is None or not getattr(student, "pk", None):
        raise ValidationError("Please select an active student.")
    db_student = UserModel.objects.filter(
        pk=student.pk,
        role=UserModel.Role.STUDENT,
        is_active=True,
    ).first()
    if db_student is None:
        raise ValidationError("Selected user must be an active student.")
    return db_student


def _validate_positive_usd_amount(amount: object) -> Decimal:
    if not isinstance(amount, Decimal) or amount <= Decimal("0.00"):
        raise ValidationError("Amount must be greater than $0.00.")
    if amount.quantize(Decimal("0.01")) != amount:
        raise ValidationError("Amount must have at most two decimal places.")
    return amount


def _validate_required_note(
    notes: object,
    *,
    label: str = "Notes",
    max_length: int = 500,
) -> str:
    clean = str(notes or "").strip()
    if not clean:
        raise ValidationError(f"{label} is required.")
    if len(clean) > max_length:
        raise ValidationError(f"{label} must be {max_length} characters or fewer.")
    return clean


def _resolve_and_assign_student(
    *,
    locked_payment: Payment,
    student: Optional["User"],
    meta: dict,
    now: datetime,
) -> None:
    if locked_payment.claimed_by_id is None:
        validated_student = _validate_active_student(student)
        locked_payment.claimed_by = validated_student
        meta["was_unasserted"] = bool(meta.get("unasserted", True))
        meta["unasserted"] = False
        meta["assigned_by_teacher_at"] = now.isoformat()
    elif student is not None and student.id != locked_payment.claimed_by_id:
        raise CryptoReviewConflictError(
            "This deposit is already assigned to another student."
        )


def _validate_verified_usdt_preconditions(
    locked_payment: Payment,
    *,
    unverified_msg: str,
) -> None:
    caps = get_crypto_review_capabilities(locked_payment)
    if not caps.is_verified:
        raise ValidationError(unverified_msg)
    if caps.is_wrong_token:
        raise ValidationError(
            "Wrong-token deposits require an explicit USD credit amount and note."
        )
    if locked_payment.net_amount <= Decimal("0.00"):
        raise ValidationError("Verified deposit amount must be greater than $0.00.")


def _finalize_manual_amount_credit(
    *,
    tenant: "Tenant",
    payment: Payment,
    amount: Decimal,
    notes: str,
    note_label: str,
    admin_user: "User",
    student: Optional["User"],
    validate_precondition,
    build_extra_meta,
) -> Payment:
    clean_amount = _validate_positive_usd_amount(amount)
    clean_notes = _validate_required_note(notes, label=note_label, max_length=500)
    if student is not None:
        student = _validate_active_student(student)

    now = timezone.now()
    with transaction.atomic():
        _, locked_payment, meta = _lock_needs_review_payment(
            tenant=tenant,
            payment=payment,
        )
        validate_precondition(locked_payment, meta)
        _resolve_and_assign_student(
            locked_payment=locked_payment,
            student=student,
            meta=meta,
            now=now,
        )
        meta["notes"] = clean_notes
        build_extra_meta(meta, clean_notes)

        locked_payment.gross_amount = clean_amount
        locked_payment.fee_amount = Decimal("0.00")
        locked_payment.net_amount = clean_amount
        locked_payment.reviewed_by = admin_user
        locked_payment.reviewed_at = now
        locked_payment.raw_metadata = meta
        locked_payment.save(
            update_fields=[
                "claimed_by",
                "gross_amount",
                "fee_amount",
                "net_amount",
                "reviewed_by",
                "reviewed_at",
                "raw_metadata",
            ]
        )

        completed = mark_payment_successful(payment=locked_payment)
        _sync_payment_fields(payment, completed)
        return completed


def approve_crypto_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    admin_user: "User",
) -> Payment:
    """
    1-click approve and credit a verified NEEDS_REVIEW crypto_usdt deposit.
    Strictly requires verified_at, non-wrong_token reason, positive net_amount,
    and an assigned student (claimed_by).
    """
    with transaction.atomic():
        _, locked_payment, _meta = _lock_needs_review_payment(
            tenant=tenant,
            payment=payment,
        )
        _validate_verified_usdt_preconditions(
            locked_payment,
            unverified_msg="Cannot 1-click approve a deposit without on-chain verification.",
        )
        if locked_payment.claimed_by_id is None:
            raise ValidationError(
                "Unassigned deposits require selecting a student before crediting."
            )

        locked_payment.reviewed_by = admin_user
        locked_payment.reviewed_at = timezone.now()
        locked_payment.save(update_fields=["reviewed_by", "reviewed_at"])

        completed = mark_payment_successful(payment=locked_payment)
        _sync_payment_fields(payment, completed)
        return completed


def assign_and_credit_crypto_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    student: "User",
    admin_user: "User",
) -> Payment:
    """
    Assign an active student to an unasserted NEEDS_REVIEW crypto deposit under
    Payment -> Wallet lock order and credit its exact verified net_amount.
    """
    validated_student = _validate_active_student(student)
    now = timezone.now()

    with transaction.atomic():
        locked_order, locked_payment, meta = _lock_needs_review_payment(
            tenant=tenant,
            payment=payment,
        )
        if locked_payment.claimed_by_id is not None or locked_order is not None:
            raise CryptoReviewConflictError(
                "This deposit has already been assigned or linked to a student order."
            )
        _validate_verified_usdt_preconditions(
            locked_payment,
            unverified_msg="Cannot assign and credit a deposit without on-chain verification.",
        )
        _resolve_and_assign_student(
            locked_payment=locked_payment,
            student=validated_student,
            meta=meta,
            now=now,
        )
        locked_payment.reviewed_by = admin_user
        locked_payment.reviewed_at = now
        locked_payment.raw_metadata = meta
        locked_payment.save(
            update_fields=[
                "claimed_by",
                "reviewed_by",
                "reviewed_at",
                "raw_metadata",
            ]
        )

        completed = mark_payment_successful(payment=locked_payment)
        _sync_payment_fields(payment, completed)
        return completed


def manual_credit_wrong_token_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    amount: Decimal,
    notes: str,
    admin_user: "User",
    student: Optional["User"] = None,
) -> Payment:
    """
    Explicitly set USD gross/net amount and mandatory audit note on a wrong_token
    NEEDS_REVIEW deposit (optionally assigning an active student) and credit wallet.
    """

    def _validate_wrong_token(_locked_payment: Payment, meta: dict) -> None:
        if (
            str(meta.get("review_reason") or "").strip()
            != ReviewReason.WRONG_TOKEN.value
        ):
            raise ValidationError(
                "Manual USD credit is only available for wrong-token deposits."
            )

    def _attach_note(meta: dict, clean_notes: str) -> None:
        meta["manual_credit_note"] = clean_notes

    return _finalize_manual_amount_credit(
        tenant=tenant,
        payment=payment,
        amount=amount,
        notes=notes,
        note_label="Audit notes",
        admin_user=admin_user,
        student=student,
        validate_precondition=_validate_wrong_token,
        build_extra_meta=_attach_note,
    )


def manual_override_crypto_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    amount: Decimal,
    notes: str,
    admin_user: "User",
    student: Optional["User"] = None,
) -> Payment:
    """
    High-friction audited manual override for unverified (verified_at is None)
    NEEDS_REVIEW deposits during prolonged RPC outages.
    """

    def _validate_unverified(_locked_payment: Payment, meta: dict) -> None:
        if meta.get("verified_at"):
            raise ValidationError(
                "On-chain verification has already completed; use standard approval instead."
            )

    def _attach_override(meta: dict, clean_notes: str) -> None:
        meta["override_reason"] = clean_notes
        meta["rpc_bypass_override"] = True

    return _finalize_manual_amount_credit(
        tenant=tenant,
        payment=payment,
        amount=amount,
        notes=notes,
        note_label="RPC-bypass justification note",
        admin_user=admin_user,
        student=student,
        validate_precondition=_validate_unverified,
        build_extra_meta=_attach_override,
    )


def _apply_reverified_matched_usdt(
    *,
    locked_payment: Payment,
    locked_order: Optional[Order],
    result: ReceiptVerificationResult,
    base_meta: dict,
    dust_threshold: Decimal,
) -> Payment:
    transfer = result.transfers[0]
    amount_usd = transfer.amount_usd
    if amount_usd is None or amount_usd < dust_threshold:
        extra = dict(base_meta)
        extra.update(transfer.raw_metadata)
        extra["amount_usd"] = str(amount_usd) if amount_usd is not None else "0.00"
        return _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.BELOW_DUST_THRESHOLD,
            extra_meta=extra,
        )

    if _is_historical_transaction(
        tenant=locked_payment.tenant,
        order=locked_order,
        block_time=result.block_time,
    ):
        extra = dict(base_meta)
        extra.update(transfer.raw_metadata)
        return _mark_payment_failed_with_reason(
            locked_payment=locked_payment,
            failure_reason=FailureReason.HISTORICAL_TRANSACTION,
            extra_meta=extra,
        )

    student = (
        locked_order.student
        if locked_order is not None
        else resolve_payment_student(locked_payment)
    )
    review_reason = _evaluate_matched_usdt_review_reason(
        tenant=locked_payment.tenant,
        student=student,
        order=locked_order,
        amount_usd=amount_usd,
        block_time=result.block_time,
        to_address=transfer.to_address,
        exclude_payment_id=locked_payment.id,
    )

    meta = dict(locked_payment.raw_metadata or {})
    meta.update(
        _build_transfer_metadata(
            tenant=locked_payment.tenant,
            transfer=transfer,
            base_meta=base_meta,
            review_reason=review_reason,
        )
    )
    if review_reason is None:
        meta["review_reason"] = ReviewReason.VERIFIED_ON_CHAIN.value

    locked_payment.external_id = (
        f"bsc_usdt:{locked_payment.txhash}:{transfer.log_index}"
    )
    locked_payment.log_index = transfer.log_index
    locked_payment.gross_amount = amount_usd
    locked_payment.fee_amount = Decimal("0.00")
    locked_payment.net_amount = amount_usd
    locked_payment.status = Payment.Status.NEEDS_REVIEW
    locked_payment.raw_metadata = meta
    locked_payment.save(
        update_fields=[
            "external_id",
            "log_index",
            "gross_amount",
            "fee_amount",
            "net_amount",
            "status",
            "raw_metadata",
        ]
    )
    return locked_payment


def reverify_pending_crypto_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    admin_user: "User",
    verifier: Optional[BscTransferVerifier] = None,
) -> VerificationRoutingResult:
    """
    Run a fresh 2-of-2 BSC RPC check OUTSIDE any database lock for an unverified
    NEEDS_REVIEW payment, then acquire Order -> Payment lock, re-assert
    NEEDS_REVIEW & verified_at is None, and update amounts/status accordingly.
    """
    current = Payment.objects.select_related("tenant", "order", "claimed_by").get(
        pk=payment.pk
    )
    if current.tenant_id != tenant.id or current.provider != CRYPTO_PROVIDER:
        raise CryptoReviewConflictError("Deposit does not belong to this workspace.")
    if current.status != Payment.Status.NEEDS_REVIEW:
        raise CryptoReviewConflictError(
            f"Deposit #{current.id} is no longer awaiting review."
        )
    if (current.raw_metadata or {}).get("verified_at"):
        raise CryptoReviewConflictError("Deposit has already been verified on-chain.")
    if not current.txhash:
        raise ValidationError("Payment has no transaction hash to verify.")

    recipient_addresses = _collect_tenant_recipient_addresses(
        tenant=current.tenant,
        order=current.order,
    )
    active_verifier = verifier if verifier is not None else BscTransferVerifier()
    result = active_verifier.verify_transaction(
        txhash=current.txhash,
        recipient_addresses=recipient_addresses,
    )

    if result.outcome in _TRANSIENT_RECEIPT_OUTCOMES:
        return VerificationRoutingResult(
            payment=current,
            outcome=result.outcome,
            resolved=False,
        )

    now = timezone.now()
    base_meta = _build_receipt_metadata(result, now)
    dust_threshold = Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))

    with transaction.atomic():
        locked_order, locked_payment, meta = _lock_needs_review_payment(
            tenant=tenant,
            payment=current,
        )
        if meta.get("verified_at"):
            raise CryptoReviewConflictError(
                "Deposit has already been verified on-chain."
            )

        created_payments: tuple[Payment, ...] = ()
        if result.outcome in (ReceiptOutcome.REVERTED, ReceiptOutcome.WRONG_RECIPIENT):
            failure_reason = (
                FailureReason.REVERTED_ON_CHAIN
                if result.outcome == ReceiptOutcome.REVERTED
                else FailureReason.WRONG_RECIPIENT
            )
            _mark_payment_failed_with_reason(
                locked_payment=locked_payment,
                failure_reason=failure_reason,
                extra_meta=base_meta,
            )
        elif result.outcome in (ReceiptOutcome.NATIVE_BNB, ReceiptOutcome.WRONG_TOKEN):
            _route_wrong_token_payment(
                locked_payment=locked_payment,
                result=result,
                base_meta=base_meta,
            )
        elif result.outcome == ReceiptOutcome.MULTIPLE_USDT_LOGS:
            locked_payment, created_payments = _route_multiple_usdt_logs(
                locked_payment=locked_payment,
                locked_order=locked_order,
                result=result,
                base_meta=base_meta,
                dust_threshold=dust_threshold,
            )
        elif result.outcome == ReceiptOutcome.MATCHED_USDT:
            locked_payment = _apply_reverified_matched_usdt(
                locked_payment=locked_payment,
                locked_order=locked_order,
                result=result,
                base_meta=base_meta,
                dust_threshold=dust_threshold,
            )
        else:
            return VerificationRoutingResult(
                payment=locked_payment,
                outcome=result.outcome,
                resolved=False,
            )

        locked_payment.reviewed_by = admin_user
        locked_payment.reviewed_at = now
        locked_payment.save(update_fields=["reviewed_by", "reviewed_at"])
        _sync_payment_fields(payment, locked_payment)

        return VerificationRoutingResult(
            payment=locked_payment,
            outcome=result.outcome,
            resolved=True,
            created_payments=created_payments,
        )


def reject_crypto_deposit(
    *,
    tenant: "Tenant",
    payment: Payment,
    reason: str,
    admin_user: "User",
) -> Payment:
    """
    Permanently reject a NEEDS_REVIEW crypto_usdt deposit with a mandatory reason
    (<= 200 chars), preserving anti-replay while keeping any unexpired PENDING
    Order open for a different TXID, and notify the student on commit.
    """
    clean_reason = _validate_required_note(
        reason,
        label="Rejection reason",
        max_length=200,
    )
    now = timezone.now()

    with transaction.atomic():
        _, locked_payment, meta = _lock_needs_review_payment(
            tenant=tenant,
            payment=payment,
        )
        meta["rejection_reason"] = clean_reason
        meta["rejected_at"] = now.isoformat()

        locked_payment.status = Payment.Status.REJECTED
        locked_payment.reviewed_by = admin_user
        locked_payment.reviewed_at = now
        locked_payment.raw_metadata = meta
        locked_payment.save(
            update_fields=["status", "reviewed_by", "reviewed_at", "raw_metadata"]
        )

        schedule_topup_rejected_notification(
            payment=locked_payment,
            reason=clean_reason,
        )
        _sync_payment_fields(payment, locked_payment)
        return locked_payment


_BSC_MAINNET_CHAIN_ID = 56


def _validate_crypto_ingestion_prerequisites(
    *,
    tenant: "Tenant",
    primary_url: str,
    secondary_url: str,
    chain_id: int,
) -> tuple[Optional[PaymentAddress], list[str]]:
    errors: list[str] = []
    if not tenant.payments_enabled:
        errors.append(
            f"Tenant {tenant.id} has payments_enabled=False; enable Phase 1 payments first."
        )

    active_address = (
        PaymentAddress.objects.filter(
            tenant=tenant,
            provider=CRYPTO_PROVIDER,
            status=PaymentAddress.Status.ACTIVE,
        )
        .order_by("id")
        .first()
    )
    if active_address is None:
        errors.append(
            f"Tenant {tenant.id} has no ACTIVE '{CRYPTO_PROVIDER}' PaymentAddress."
        )

    if chain_id != _BSC_MAINNET_CHAIN_ID:
        errors.append(
            f"BSC_CHAIN_ID must be {_BSC_MAINNET_CHAIN_ID} for mainnet ingestion, got {chain_id}."
        )

    if not primary_url or not secondary_url:
        errors.append(
            "Both BSC_RPC_PRIMARY_URL and BSC_RPC_SECONDARY_URL must be configured."
        )
    elif primary_url.rstrip("/") == secondary_url.rstrip("/"):
        errors.append(
            "BSC_RPC_PRIMARY_URL and BSC_RPC_SECONDARY_URL must be distinct endpoints."
        )

    return active_address, errors


def _probe_dual_bsc_nodes(
    *,
    client: BscRpcClient,
    primary_url: str,
    secondary_url: str,
) -> tuple[NodeHealth, NodeHealth]:
    try:
        primary_health = client.probe_node(primary_url)
        secondary_health = client.probe_node(secondary_url)
    except BscRpcError as exc:
        raise ValidationError(f"BSC RPC probe failed: {exc}") from exc

    for label, health in (
        ("Primary", primary_health),
        ("Secondary", secondary_health),
    ):
        if health.chain_id != _BSC_MAINNET_CHAIN_ID:
            raise ValidationError(
                f"{label} RPC node reported chainId {health.chain_id}, expected {_BSC_MAINNET_CHAIN_ID}."
            )
        if health.latest_block <= 0 or health.safe_block < 0:
            raise ValidationError(
                f"{label} RPC node returned invalid block height "
                f"(latest={health.latest_block}, safe={health.safe_block})."
            )
    return primary_health, secondary_health


def _build_enable_crypto_ingestion_result(
    *,
    tenant: "Tenant",
    active_address: PaymentAddress,
    primary_health: NodeHealth,
    secondary_health: NodeHealth,
    agreed_safe_block: int,
    initial_scan_block: int,
    scan_state_block: int,
    scan_state_initialized: bool,
    already_enabled: bool,
    ingestion_enabled: bool,
    ingestion_enabled_at: Optional[str],
    committed: bool,
) -> dict:
    return {
        "tenant_id": tenant.id,
        "tenant_name": tenant.name,
        "active_address": active_address.address,
        "chain_id": primary_health.chain_id,
        "primary_safe_block": primary_health.safe_block,
        "secondary_safe_block": secondary_health.safe_block,
        "agreed_safe_block": agreed_safe_block,
        "initial_scan_block": initial_scan_block,
        "scan_state_block": scan_state_block,
        "scan_state_initialized": scan_state_initialized,
        "already_enabled": already_enabled,
        "ingestion_enabled": ingestion_enabled,
        "ingestion_enabled_at": ingestion_enabled_at,
        "committed": committed,
    }


def enable_crypto_ingestion(
    *,
    tenant_id: int,
    confirm: bool = False,
    client: Optional[BscRpcClient] = None,
) -> dict:
    """
    Validate prerequisites and probe both Primary and Secondary BSC RPC nodes for
    automated crypto_usdt ingestion. In `--confirm` mode, atomically initializes
    BlockchainScanState (when last_scanned_block == 0) and enables
    TenantPaymentAccount(provider='crypto_usdt', ingestion_enabled=True).
    """
    from accounts.models import Tenant

    active_client = client if client is not None else BscRpcClient()
    primary_url = active_client.primary_url
    secondary_url = active_client.secondary_url

    tenant = Tenant.objects.get(pk=tenant_id)
    active_address, errors = _validate_crypto_ingestion_prerequisites(
        tenant=tenant,
        primary_url=primary_url,
        secondary_url=secondary_url,
        chain_id=active_client.chain_id,
    )
    if errors:
        raise ValidationError(errors)

    primary_health, secondary_health = _probe_dual_bsc_nodes(
        client=active_client,
        primary_url=primary_url,
        secondary_url=secondary_url,
    )
    agreed_safe_block = min(primary_health.safe_block, secondary_health.safe_block)
    lookback_blocks = int(getattr(settings, "BSC_INITIAL_LOOKBACK_BLOCKS", 200))
    initial_scan_block = max(0, agreed_safe_block - lookback_blocks)

    existing_scan_state = BlockchainScanState.objects.filter(
        provider=CRYPTO_PROVIDER
    ).first()
    existing_account = TenantPaymentAccount.objects.filter(
        tenant=tenant,
        provider=CRYPTO_PROVIDER,
    ).first()

    if not confirm:
        current_scan_block = (
            existing_scan_state.last_scanned_block if existing_scan_state else 0
        )
        return _build_enable_crypto_ingestion_result(
            tenant=tenant,
            active_address=active_address,
            primary_health=primary_health,
            secondary_health=secondary_health,
            agreed_safe_block=agreed_safe_block,
            initial_scan_block=initial_scan_block,
            scan_state_block=(
                current_scan_block if current_scan_block > 0 else initial_scan_block
            ),
            scan_state_initialized=bool(
                existing_scan_state and existing_scan_state.last_scanned_block > 0
            ),
            already_enabled=bool(
                existing_account and existing_account.ingestion_enabled
            ),
            ingestion_enabled=bool(
                existing_account and existing_account.ingestion_enabled
            ),
            ingestion_enabled_at=(
                (existing_account.config or {}).get("ingestion_enabled_at")
                if existing_account
                else None
            ),
            committed=False,
        )

    now = timezone.now()
    with transaction.atomic():
        locked_tenant = Tenant.objects.select_for_update().get(pk=tenant_id)
        locked_address, locked_errors = _validate_crypto_ingestion_prerequisites(
            tenant=locked_tenant,
            primary_url=primary_url,
            secondary_url=secondary_url,
            chain_id=active_client.chain_id,
        )
        if locked_errors:
            raise ValidationError(locked_errors)

        (
            scan_state,
            scan_created,
        ) = BlockchainScanState.objects.select_for_update().get_or_create(
            provider=CRYPTO_PROVIDER,
            defaults={"last_scanned_block": initial_scan_block},
        )
        scan_state_initialized = scan_created
        if not scan_created and scan_state.last_scanned_block == 0:
            scan_state.last_scanned_block = initial_scan_block
            scan_state.save(update_fields=["last_scanned_block"])
            scan_state_initialized = True

        (
            account,
            account_created,
        ) = TenantPaymentAccount.objects.select_for_update().get_or_create(
            tenant=locked_tenant,
            provider=CRYPTO_PROVIDER,
            defaults={
                "ingestion_enabled": True,
                "config": {"ingestion_enabled_at": now.isoformat()},
            },
        )
        already_enabled = (not account_created) and bool(account.ingestion_enabled)
        config = dict(account.config or {})
        if not config.get("ingestion_enabled_at"):
            config["ingestion_enabled_at"] = now.isoformat()
        if not account_created:
            account.ingestion_enabled = True
            account.config = config
            account.save(update_fields=["ingestion_enabled", "config", "updated_at"])

        return _build_enable_crypto_ingestion_result(
            tenant=locked_tenant,
            active_address=locked_address,
            primary_health=primary_health,
            secondary_health=secondary_health,
            agreed_safe_block=agreed_safe_block,
            initial_scan_block=initial_scan_block,
            scan_state_block=scan_state.last_scanned_block,
            scan_state_initialized=scan_state_initialized,
            already_enabled=already_enabled,
            ingestion_enabled=account.ingestion_enabled,
            ingestion_enabled_at=config["ingestion_enabled_at"],
            committed=True,
        )


def __getattr__(name: str) -> object:
    if name in ("get_monitored_addresses", "scan_finalized_blocks"):
        from payments.providers.crypto_usdt import sweeper

        return getattr(sweeper, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
