import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from enum import Enum
from time import monotonic
from typing import TYPE_CHECKING, Optional

import sentry_sdk
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from payments.eip55 import to_eip55_address
from payments.exceptions import TopupOrderConflictError
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt.rpc import (
    BscBlockRangeLimitError,
    BscRpcClient,
    BscRpcError,
    BscRpcTransportError,
    normalize_evm_address,
    parse_hex_int,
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
_RETIRED_ADDRESS_LOOKBACK_DAYS = 30
_PRE_ORDER_WINDOW_HOURS = 24
_STUCK_PAYMENT_RECOVERY_AGE_SECONDS = 30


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

    if amount_usd < tenant.min_topup_amount:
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

        if locked_order.status == Order.Status.CANCELLED:
            raise TopupOrderConflictError(
                "Cancelled top-up orders cannot accept transaction submissions."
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
) -> dict:
    is_retired = _is_retired_recipient_address(
        tenant=tenant, to_address=transfer.to_address
    )
    meta = dict(base_meta)
    meta.update(transfer.raw_metadata)
    meta.update(
        {
            "from_address": transfer.from_address,
            "to_address": transfer.to_address,
            "retired_address_deposit": is_retired,
        }
    )
    if review_reason is not None:
        meta["review_reason"] = review_reason.value
    if unasserted:
        meta["unasserted"] = True
    return meta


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
        extra_payment = Payment.objects.create(
            tenant=locked_payment.tenant,
            order=None,
            claimed_by=None,
            provider=CRYPTO_PROVIDER,
            external_id=f"bsc_usdt:{txhash}:{extra_transfer.log_index}",
            txhash=txhash,
            log_index=extra_transfer.log_index,
            gross_amount=extra_transfer.amount_usd,
            fee_amount=Decimal("0.00"),
            net_amount=extra_transfer.amount_usd,
            currency=locked_payment.currency,
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata=extra_meta,
        )
        schedule_topup_needs_review_notification(payment=extra_payment)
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


def _try_normalize_evm_address(raw_value: object) -> Optional[str]:
    if not isinstance(raw_value, str):
        return None
    try:
        return normalize_evm_address(raw_value)
    except ValueError:
        return None


def _collect_monitored_address_owners(
    *,
    now: Optional[datetime] = None,
) -> dict[str, "Tenant"]:
    """
    Collect normalized lowercase monitored receiving addresses mapped to their
    owning Tenant, strictly scoped to tenants with ingestion_enabled=True.
    """
    current_time = now or timezone.now()
    enabled_tenant_ids = list(
        TenantPaymentAccount.objects.filter(
            provider=CRYPTO_PROVIDER,
            ingestion_enabled=True,
        ).values_list("tenant_id", flat=True)
    )
    if not enabled_tenant_ids:
        return {}

    retired_cutoff = current_time - timedelta(days=_RETIRED_ADDRESS_LOOKBACK_DAYS)
    grace_hours = int(getattr(settings, "ORDER_GRACE_HOURS", 24))
    order_grace_cutoff = current_time - timedelta(hours=grace_hours)

    owners: dict[str, "Tenant"] = {}

    address_rows = (
        PaymentAddress.objects.select_related("tenant__teacher_profile__user")
        .filter(
            tenant_id__in=enabled_tenant_ids,
            provider=CRYPTO_PROVIDER,
        )
        .filter(
            Q(
                status__in=[
                    PaymentAddress.Status.ACTIVE,
                    PaymentAddress.Status.PENDING_ACTIVATION,
                ]
            )
            | Q(status=PaymentAddress.Status.RETIRED, retired_at__gte=retired_cutoff)
        )
    )
    for addr_row in address_rows:
        normalized = _try_normalize_evm_address(addr_row.address)
        if normalized is not None:
            owners[normalized] = addr_row.tenant

    order_rows = Order.objects.select_related("tenant__teacher_profile__user").filter(
        tenant_id__in=enabled_tenant_ids,
        status__in=[Order.Status.PENDING, Order.Status.EXPIRED],
        expires_at__gte=order_grace_cutoff,
    )
    for order_row in order_rows:
        snapshot = order_row.payment_instructions_snapshot
        if not isinstance(snapshot, dict):
            continue
        provider_val = snapshot.get("provider")
        if provider_val not in (None, "", CRYPTO_PROVIDER):
            continue
        for key in ("address", "receiving_address"):
            normalized = _try_normalize_evm_address(snapshot.get(key))
            if normalized is not None:
                owners.setdefault(normalized, order_row.tenant)

    return owners


def get_monitored_addresses(*, now: Optional[datetime] = None) -> set[str]:
    """
    Return the canonical EIP-55 union of monitored receiving addresses across all
    tenants with TenantPaymentAccount(provider="crypto_usdt", ingestion_enabled=True).
    """
    owners = _collect_monitored_address_owners(now=now)
    return {to_eip55_address(addr[2:]) for addr in owners}


def _acquire_sweeper_lease(
    *, now: datetime
) -> Optional[tuple[BlockchainScanState, datetime]]:
    """
    Acquire a non-blocking lease on BlockchainScanState(provider="crypto_usdt")
    inside an immediate-commit atomic transaction without holding row locks open
    during external RPC calls.
    """
    BlockchainScanState.objects.get_or_create(provider=CRYPTO_PROVIDER)
    with transaction.atomic():
        state = (
            BlockchainScanState.objects.select_for_update(skip_locked=True)
            .filter(provider=CRYPTO_PROVIDER)
            .first()
        )
        if state is None:
            return None
        if state.locked_until is not None and state.locked_until > now:
            return None

        lease_seconds = int(getattr(settings, "BSC_SCAN_LEASE_SECONDS", 90))
        lease_until = now + timedelta(seconds=lease_seconds)
        state.locked_until = lease_until
        state.save(update_fields=["locked_until"])
        return state, lease_until


def _release_sweeper_lease(*, lease_until: datetime) -> None:
    """Release our active BlockchainScanState lease without clobbering a newer lease."""
    with transaction.atomic():
        BlockchainScanState.objects.filter(
            provider=CRYPTO_PROVIDER,
            locked_until=lease_until,
        ).update(locked_until=None)


def _fetch_chunk_block_time(
    client: BscRpcClient,
    block_number: int,
    *,
    fallback_time: datetime,
) -> datetime:
    """
    Fetch the UTC timestamp of a finalized block across configured RPC endpoints.
    Falls back to `fallback_time` only when nodes return null or omit timestamp.
    """
    candidates = []
    for url in (client.primary_url, client.secondary_url, client.read_fallback_url):
        if url and url not in candidates:
            candidates.append(url)

    last_rpc_error: Optional[BscRpcError] = None
    for url in candidates:
        try:
            block_obj = client.get_block_by_number(url, block_number)
        except BscRpcError as exc:
            last_rpc_error = exc
            continue
        if block_obj is None:
            continue
        raw_ts = block_obj.get("timestamp")
        if raw_ts is None:
            continue
        ts_int = parse_hex_int(raw_ts, field_name="block.timestamp")
        return datetime.fromtimestamp(ts_int, tz=dt_timezone.utc)

    if last_rpc_error is not None:
        raise last_rpc_error
    return fallback_time


def _record_scan_chunk_progress(
    *,
    state: BlockchainScanState,
    last_scanned_block: int,
    last_scanned_block_time: Optional[datetime],
) -> None:
    update_kwargs = {
        "last_scanned_block": last_scanned_block,
        "last_scanned_at": timezone.now(),
        "consecutive_failures": 0,
        "last_error": "",
    }
    if last_scanned_block_time is not None:
        update_kwargs["last_scanned_block_time"] = last_scanned_block_time
    with transaction.atomic():
        BlockchainScanState.objects.filter(provider=CRYPTO_PROVIDER).update(
            **update_kwargs
        )
    state.last_scanned_block = last_scanned_block
    if last_scanned_block_time is not None:
        state.last_scanned_block_time = last_scanned_block_time
    state.consecutive_failures = 0
    state.last_error = ""


def _record_scan_failure(
    *,
    state: BlockchainScanState,
    exc: Exception,
) -> int:
    error_text = str(exc)[:2000]
    with transaction.atomic():
        BlockchainScanState.objects.filter(provider=CRYPTO_PROVIDER).update(
            consecutive_failures=F("consecutive_failures") + 1,
            last_error=error_text,
            last_scanned_at=timezone.now(),
        )
        refreshed = BlockchainScanState.objects.get(provider=CRYPTO_PROVIDER)
    state.consecutive_failures = refreshed.consecutive_failures
    state.last_error = refreshed.last_error
    return refreshed.consecutive_failures


class _TransientSweepError(BscRpcError):
    """Raised internally when a discovered candidate tx fails 2-of-2 finality/quorum."""


def _group_discovered_logs(raw_logs: list[dict]) -> dict[str, list[int]]:
    """Group non-removed eth_getLogs entries by lowercase txhash preserving order."""
    grouped: dict[str, list[int]] = {}
    for entry in raw_logs:
        raw_removed = entry.get("removed")
        if raw_removed is True or (
            isinstance(raw_removed, str) and raw_removed.strip().lower() == "true"
        ):
            continue
        txhash = str(entry.get("transactionHash") or "").strip().lower()
        if not txhash:
            continue
        log_index = parse_hex_int(entry.get("logIndex"), field_name="logIndex")
        indices = grouped.setdefault(txhash, [])
        if log_index not in indices:
            indices.append(log_index)
    return grouped


def _classify_txhash_payments(
    active_payments: list[Payment],
) -> tuple[bool, Optional[Payment], set[int]]:
    """
    Inspect non-FAILED payments matching a txhash.
    Returns (skip_entire_tx, pending_verification_payment, suppressed_log_indices).
    """
    if any(p.provider != CRYPTO_PROVIDER for p in active_payments):
        return True, None, set()
    if any(
        p.status == Payment.Status.REJECTED and p.log_index is None
        for p in active_payments
    ):
        return True, None, set()

    pending = next(
        (
            p
            for p in active_payments
            if p.status == Payment.Status.PENDING_VERIFICATION and p.log_index is None
        ),
        None,
    )
    suppressed = {p.log_index for p in active_payments if p.log_index is not None}
    return False, pending, suppressed


def _capture_unasserted_transfers(
    *,
    txhash: str,
    result: ReceiptVerificationResult,
    address_owners: dict[str, "Tenant"],
    dust_threshold: Decimal,
    verified_at: datetime,
) -> int:
    """
    Create unasserted NEEDS_REVIEW Payment rows for qualifying >= dust_threshold
    transfers in a 2-of-2 verified receipt, without guessing student ownership.
    """
    base_meta = _build_receipt_metadata(result, verified_at)
    qualifying_by_tenant: dict[int, int] = {}
    for transfer in result.transfers:
        if transfer.amount_usd is None or transfer.amount_usd < dust_threshold:
            continue
        owner_tenant = address_owners.get(transfer.to_address.lower())
        if owner_tenant is not None:
            qualifying_by_tenant[owner_tenant.id] = (
                qualifying_by_tenant.get(owner_tenant.id, 0) + 1
            )

    created_count = 0
    for transfer in result.transfers:
        if transfer.amount_usd is None or transfer.amount_usd < dust_threshold:
            logger.info(
                "Ignoring dust BEP-20 USDT transfer below threshold: "
                "txhash=%s log_index=%s amount=%s",
                txhash,
                transfer.log_index,
                transfer.amount_usd,
            )
            continue

        owner_tenant = address_owners.get(transfer.to_address.lower())
        if owner_tenant is None:
            continue

        is_retired = _is_retired_recipient_address(
            tenant=owner_tenant,
            to_address=transfer.to_address,
        )
        if is_retired:
            review_reason = ReviewReason.RETIRED_ADDRESS
        elif qualifying_by_tenant.get(owner_tenant.id, 0) > 1:
            review_reason = ReviewReason.MULTIPLE_TRANSFERS
        else:
            review_reason = ReviewReason.UNASSERTED

        meta = _build_transfer_metadata(
            tenant=owner_tenant,
            transfer=transfer,
            base_meta=base_meta,
            review_reason=review_reason,
            unasserted=True,
        )
        if len(result.transfers) > 1:
            meta["batch_log_count"] = len(result.transfers)

        external_id = f"bsc_usdt:{txhash}:{transfer.log_index}"
        try:
            with transaction.atomic():
                active_rows = _find_matching_active_payments(
                    txhash,
                    lock=True,
                    extra_external_id=external_id,
                )
                skip_all, pending_row, suppressed_indices = _classify_txhash_payments(
                    active_rows
                )
                if (
                    skip_all
                    or pending_row is not None
                    or transfer.log_index in suppressed_indices
                    or any(p.external_id == external_id for p in active_rows)
                ):
                    continue

                created_payment = Payment.objects.create(
                    tenant=owner_tenant,
                    order=None,
                    claimed_by=None,
                    provider=CRYPTO_PROVIDER,
                    external_id=external_id,
                    txhash=txhash,
                    log_index=transfer.log_index,
                    gross_amount=transfer.amount_usd,
                    fee_amount=Decimal("0.00"),
                    net_amount=transfer.amount_usd,
                    currency=owner_tenant.default_currency,
                    status=Payment.Status.NEEDS_REVIEW,
                    raw_metadata=meta,
                )
                schedule_topup_needs_review_notification(payment=created_payment)
                created_count += 1
        except IntegrityError:
            logger.info(
                "Skipped concurrent duplicate unasserted transfer: txhash=%s log_index=%s",
                txhash,
                transfer.log_index,
            )
    return created_count


def _process_discovered_chunk_logs(
    *,
    raw_logs: list[dict],
    verifier: BscTransferVerifier,
    monitored_addresses: set[str],
    address_owners: dict[str, "Tenant"],
    dust_threshold: Decimal,
) -> int:
    grouped = _group_discovered_logs(raw_logs)
    if not grouped:
        return 0

    captured = 0
    for txhash, discovered_indices in grouped.items():
        active_payments = _find_matching_active_payments(txhash)
        skip_all, pending_payment, suppressed_indices = _classify_txhash_payments(
            active_payments
        )
        if skip_all:
            continue

        if pending_payment is not None:
            routing = verify_crypto_payment(
                payment=pending_payment,
                verifier=verifier,
            )
            if not routing.already_resolved and not routing.resolved:
                outcome_name = routing.outcome.value if routing.outcome else "UNKNOWN"
                raise _TransientSweepError(
                    f"Transient 2-of-2 receipt verification outcome "
                    f"{outcome_name} for {txhash}"
                )
            if routing.resolved:
                captured += 1 + len(routing.created_payments)
            continue

        if not any(idx not in suppressed_indices for idx in discovered_indices):
            continue

        result = verifier.verify_transaction(
            txhash=txhash,
            recipient_addresses=monitored_addresses,
        )
        if result.outcome in _TRANSIENT_RECEIPT_OUTCOMES:
            raise _TransientSweepError(
                f"Transient 2-of-2 receipt verification outcome "
                f"{result.outcome.value} for {txhash}: {result.error_detail}"
            )
        if result.outcome not in (
            ReceiptOutcome.MATCHED_USDT,
            ReceiptOutcome.MULTIPLE_USDT_LOGS,
        ):
            continue

        captured += _capture_unasserted_transfers(
            txhash=txhash,
            result=result,
            address_owners=address_owners,
            dust_threshold=dust_threshold,
            verified_at=timezone.now(),
        )
    return captured


def _capture_scan_sentry_error(
    *,
    state: BlockchainScanState,
    alert_type: str,
    message: str,
    extra_tags: dict[str, str],
    extra_context: dict[str, object],
) -> None:
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("provider", CRYPTO_PROVIDER)
        scope.set_tag("alert_type", alert_type)
        for key, val in extra_tags.items():
            scope.set_tag(key, val)
        scope.set_context(
            "blockchain_scan",
            {
                "provider": CRYPTO_PROVIDER,
                "last_scanned_block": state.last_scanned_block,
                "last_scanned_block_time": (
                    state.last_scanned_block_time.isoformat()
                    if state.last_scanned_block_time
                    else None
                ),
                "consecutive_failures": state.consecutive_failures,
                "last_error": state.last_error,
                **extra_context,
            },
        )
        sentry_sdk.capture_message(message, level="error")


def _emit_sweeper_sentry_alerts(
    *,
    state: BlockchainScanState,
    now: datetime,
) -> None:
    failure_threshold = int(getattr(settings, "BSC_SCAN_FAILURE_ALERT_THRESHOLD", 5))
    if state.consecutive_failures >= failure_threshold:
        _capture_scan_sentry_error(
            state=state,
            alert_type="bsc_scan_failures",
            message=(
                f"BSC block sweeper consecutive failures reached "
                f"{state.consecutive_failures} (threshold={failure_threshold}): "
                f"{state.last_error}"
            ),
            extra_tags={"consecutive_failures": str(state.consecutive_failures)},
            extra_context={"threshold": failure_threshold},
        )

    lag_minutes = int(getattr(settings, "BSC_SCAN_LAG_ALERT_MINUTES", 15))
    if state.last_scanned_block_time is not None:
        lag = now - state.last_scanned_block_time
        if lag > timedelta(minutes=lag_minutes):
            lag_mins_val = int(lag.total_seconds() // 60)
            _capture_scan_sentry_error(
                state=state,
                alert_type="BlockchainScanLag",
                message=(
                    f"BlockchainScanLag > {lag_minutes} minutes: "
                    f"last_scanned_block={state.last_scanned_block} is "
                    f"{lag_mins_val}m behind "
                    f"(last_scanned_block_time={state.last_scanned_block_time.isoformat()})"
                ),
                extra_tags={"lag_minutes": str(lag_mins_val)},
                extra_context={
                    "lag_minutes": lag_mins_val,
                    "threshold_minutes": lag_minutes,
                },
            )


def _recover_stuck_pending_payments(
    *,
    verifier: BscTransferVerifier,
    now: datetime,
) -> int:
    """
    Re-run verification and timeout escalation for PENDING_VERIFICATION
    crypto_usdt payments older than 30 seconds (e.g. after worker restarts or
    broker outages).
    """
    stuck_cutoff = now - timedelta(seconds=_STUCK_PAYMENT_RECOVERY_AGE_SECONDS)
    stuck_payment_ids = list(
        Payment.objects.filter(
            provider=CRYPTO_PROVIDER,
            status=Payment.Status.PENDING_VERIFICATION,
            created_at__lte=stuck_cutoff,
        )
        .order_by("created_at", "id")
        .values_list("id", flat=True)
    )
    recovered = 0
    for payment_id in stuck_payment_ids:
        try:
            outcome = process_txid_verification(
                payment_id=payment_id,
                verifier=verifier,
            )
            if outcome.status_label in ("completed", "needs_review", "failed"):
                recovered += 1
        except Exception:
            logger.exception(
                "Stuck payment recovery failed for Payment #%s.",
                payment_id,
            )
    return recovered


def _sweep_finalized_range(
    *,
    state: BlockchainScanState,
    client: BscRpcClient,
    verifier: BscTransferVerifier,
    effective_chunk_size: int,
    min_chunk_size: int,
    max_duration: float,
    current_time: datetime,
    fallback_now: Optional[datetime],
) -> int:
    """
    Probe Primary/Secondary nodes for safe finality height, initialize cold-start
    cursor if at 0, and scan finalized blocks in adaptive time-bounded chunks.
    """
    primary_url = client.primary_url
    secondary_url = client.secondary_url
    if not primary_url or not secondary_url:
        raise BscRpcTransportError(
            "Both Primary and Secondary BSC RPC URLs are required for block sweeping."
        )
    primary_health = client.probe_node(primary_url)
    secondary_health = client.probe_node(secondary_url)
    safe_block = min(primary_health.safe_block, secondary_health.safe_block)

    if state.last_scanned_block == 0:
        lookback = int(getattr(settings, "BSC_INITIAL_LOOKBACK_BLOCKS", 200))
        cold_start_block = max(0, safe_block - lookback)
        if cold_start_block > 0:
            with transaction.atomic():
                BlockchainScanState.objects.filter(
                    provider=CRYPTO_PROVIDER,
                    last_scanned_block=0,
                ).update(last_scanned_block=cold_start_block)
            state.last_scanned_block = cold_start_block

    address_owners = _collect_monitored_address_owners(now=current_time)
    monitored_addresses = {to_eip55_address(addr[2:]) for addr in address_owners}
    dust_threshold = Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))
    from_block = state.last_scanned_block + 1
    started_at = monotonic()

    if from_block > safe_block:
        fallback_block_time = (
            state.last_scanned_block_time
            if state.last_scanned_block_time is not None
            else _fetch_chunk_block_time(
                client,
                state.last_scanned_block,
                fallback_time=fallback_now or timezone.now(),
            )
        )
        _record_scan_chunk_progress(
            state=state,
            last_scanned_block=state.last_scanned_block,
            last_scanned_block_time=fallback_block_time,
        )
        return 0

    captured = 0
    while from_block <= safe_block:
        if monotonic() - started_at >= max_duration:
            break
        to_block = min(safe_block, from_block + effective_chunk_size - 1)
        attempted_span = to_block - from_block + 1
        try:
            raw_logs = client.get_transfer_logs(
                from_block=from_block,
                to_block=to_block,
                addresses=monitored_addresses,
            )
        except BscBlockRangeLimitError:
            if attempted_span <= min_chunk_size:
                raise
            effective_chunk_size = max(min_chunk_size, attempted_span // 2)
            continue

        captured += _process_discovered_chunk_logs(
            raw_logs=raw_logs,
            verifier=verifier,
            monitored_addresses=monitored_addresses,
            address_owners=address_owners,
            dust_threshold=dust_threshold,
        )
        block_time = _fetch_chunk_block_time(
            client,
            to_block,
            fallback_time=fallback_now or timezone.now(),
        )
        _record_scan_chunk_progress(
            state=state,
            last_scanned_block=to_block,
            last_scanned_block_time=block_time,
        )
        from_block = to_block + 1

    return captured


def scan_finalized_blocks(
    *,
    client: Optional[BscRpcClient] = None,
    verifier: Optional[BscTransferVerifier] = None,
    chunk_size: Optional[int] = None,
    max_duration_seconds: Optional[float] = None,
    now: Optional[datetime] = None,
) -> int:
    """
    Sweep finalized BSC blocks for monitored tenant receiving addresses and
    recover stuck PENDING_VERIFICATION crypto_usdt payments.
    """
    current_time = now or timezone.now()
    has_enabled_tenant = TenantPaymentAccount.objects.filter(
        provider=CRYPTO_PROVIDER,
        ingestion_enabled=True,
    ).exists()
    has_stuck_payments = Payment.objects.filter(
        provider=CRYPTO_PROVIDER,
        status=Payment.Status.PENDING_VERIFICATION,
        created_at__lte=current_time
        - timedelta(seconds=_STUCK_PAYMENT_RECOVERY_AGE_SECONDS),
    ).exists()
    if not has_enabled_tenant and not has_stuck_payments:
        return 0

    lease = _acquire_sweeper_lease(now=current_time)
    if lease is None:
        return 0

    state, lease_until = lease
    active_verifier = (
        verifier if verifier is not None else BscTransferVerifier(client=client)
    )
    active_client = client if client is not None else active_verifier._client
    effective_chunk_size = max(
        1,
        int(
            chunk_size
            if chunk_size is not None
            else getattr(settings, "BSC_SCAN_CHUNK_SIZE", 500)
        ),
    )
    min_chunk_size = max(1, int(getattr(settings, "BSC_SCAN_MIN_CHUNK_SIZE", 10)))
    max_duration = float(
        max_duration_seconds
        if max_duration_seconds is not None
        else getattr(settings, "BSC_SCAN_MAX_DURATION_SECONDS", 45)
    )

    processed_count = 0
    try:
        if has_enabled_tenant:
            try:
                processed_count += _sweep_finalized_range(
                    state=state,
                    client=active_client,
                    verifier=active_verifier,
                    effective_chunk_size=effective_chunk_size,
                    min_chunk_size=min_chunk_size,
                    max_duration=max_duration,
                    current_time=current_time,
                    fallback_now=now,
                )
            except BscRpcError as exc:
                failures = _record_scan_failure(state=state, exc=exc)
                logger.warning(
                    "BSC block sweeper RPC failure (consecutive_failures=%s): %s",
                    failures,
                    exc,
                )
            except Exception as exc:
                _record_scan_failure(state=state, exc=exc)
                _emit_sweeper_sentry_alerts(state=state, now=current_time)
                raise

            _emit_sweeper_sentry_alerts(state=state, now=current_time)

        processed_count += _recover_stuck_pending_payments(
            verifier=active_verifier,
            now=current_time,
        )
        return processed_count
    finally:
        _release_sweeper_lease(lease_until=lease_until)
