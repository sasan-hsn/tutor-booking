import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import TYPE_CHECKING, Optional

import sentry_sdk
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from payments.eip55 import to_eip55_address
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
from payments.providers.crypto_usdt.services import (
    _TRANSIENT_RECEIPT_OUTCOMES,
    CRYPTO_PROVIDER,
    ReviewReason,
    _build_receipt_metadata,
    _build_transfer_metadata,
    _find_matching_active_payments,
    _is_retired_recipient_address,
    create_needs_review_crypto_payment,
    process_txid_verification,
    verify_crypto_payment,
)
from payments.providers.crypto_usdt.verifier import (
    BscTransferVerifier,
    ReceiptOutcome,
    ReceiptVerificationResult,
    parse_removed_flag,
)
from payments.services import schedule_topup_needs_review_notification

if TYPE_CHECKING:
    from accounts.models import Tenant

logger = logging.getLogger(__name__)

_RETIRED_ADDRESS_LOOKBACK_DAYS = 30
_STUCK_PAYMENT_RECOVERY_AGE_SECONDS = 30


@dataclass(frozen=True)
class _SweepConfig:
    chunk_size: int
    min_chunk_size: int
    max_duration_seconds: float
    dust_threshold: Decimal
    lookback_blocks: int


@dataclass(frozen=True)
class _DiscoveredLog:
    log_index: int
    to_address: Optional[str]


@dataclass(frozen=True)
class _TxhashPaymentClassification:
    skip_entire_tx: bool
    pending_payments: tuple[Payment, ...]
    suppressed_log_indices: frozenset[int]
    suppressed_tenant_ids: frozenset[int]


class _TransientSweepError(BscRpcError):
    """Raised internally when a discovered candidate tx fails 2-of-2 finality/quorum."""


def _try_normalize_evm_address(raw_value: object) -> Optional[str]:
    if not isinstance(raw_value, str):
        return None
    try:
        return normalize_evm_address(raw_value)
    except ValueError:
        return None


def _to_eip55_address_set(addresses: object) -> set[str]:
    return {to_eip55_address(addr) for addr in addresses}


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
    return _to_eip55_address_set(_collect_monitored_address_owners(now=now))


def _acquire_sweeper_lease(
    *, now: datetime
) -> Optional[tuple[BlockchainScanState, datetime]]:
    """
    Acquire a non-blocking lease on BlockchainScanState(provider="crypto_usdt")
    inside an immediate-commit atomic transaction without holding row locks open
    during external RPC calls.
    """
    with transaction.atomic():
        state = (
            BlockchainScanState.objects.select_for_update(skip_locked=True)
            .filter(provider=CRYPTO_PROVIDER)
            .first()
        )
        if state is None:
            if BlockchainScanState.objects.filter(provider=CRYPTO_PROVIDER).exists():
                return None
            try:
                with transaction.atomic():
                    state = BlockchainScanState.objects.create(provider=CRYPTO_PROVIDER)
            except IntegrityError:
                return None
            state = (
                BlockchainScanState.objects.select_for_update(skip_locked=True)
                .filter(pk=state.pk)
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


def _extract_topic_recipient(entry: dict) -> Optional[str]:
    topics = entry.get("topics")
    if not isinstance(topics, list) or len(topics) < 3:
        return None
    raw_topic = topics[2]
    if not isinstance(raw_topic, str):
        return None
    cleaned = raw_topic.strip().lower()
    if len(cleaned) != 66 or not cleaned.startswith("0x"):
        return None
    return _try_normalize_evm_address("0x" + cleaned[26:])


def _group_discovered_logs(raw_logs: list[dict]) -> dict[str, list[_DiscoveredLog]]:
    """Group non-removed eth_getLogs entries by lowercase txhash preserving order."""
    grouped: dict[str, list[_DiscoveredLog]] = {}
    seen_indices: dict[str, set[int]] = {}
    for entry in raw_logs:
        if parse_removed_flag(entry.get("removed")):
            continue
        txhash = str(entry.get("transactionHash") or "").strip().lower()
        if not txhash:
            continue
        log_index = parse_hex_int(entry.get("logIndex"), field_name="logIndex")
        tx_seen = seen_indices.setdefault(txhash, set())
        if log_index in tx_seen:
            continue
        tx_seen.add(log_index)
        grouped.setdefault(txhash, []).append(
            _DiscoveredLog(
                log_index=log_index,
                to_address=_extract_topic_recipient(entry),
            )
        )
    return grouped


def _classify_txhash_payments(
    active_payments: list[Payment],
) -> _TxhashPaymentClassification:
    """
    Inspect non-FAILED payments matching a txhash and classify tx-wide skips,
    in-flight PENDING_VERIFICATION rows, log_index suppressions, and tenant-level
    NEEDS_REVIEW/COMPLETED suppressions for unindexed (log_index IS NULL) rows.
    """
    if any(p.provider != CRYPTO_PROVIDER for p in active_payments):
        return _TxhashPaymentClassification(
            skip_entire_tx=True,
            pending_payments=(),
            suppressed_log_indices=frozenset(),
            suppressed_tenant_ids=frozenset(),
        )
    if any(
        p.status == Payment.Status.REJECTED and p.log_index is None
        for p in active_payments
    ):
        return _TxhashPaymentClassification(
            skip_entire_tx=True,
            pending_payments=(),
            suppressed_log_indices=frozenset(),
            suppressed_tenant_ids=frozenset(),
        )

    unindexed_suppressive = [
        p
        for p in active_payments
        if p.status in (Payment.Status.NEEDS_REVIEW, Payment.Status.COMPLETED)
        and p.log_index is None
    ]
    if any(p.tenant_id is None for p in unindexed_suppressive):
        return _TxhashPaymentClassification(
            skip_entire_tx=True,
            pending_payments=(),
            suppressed_log_indices=frozenset(),
            suppressed_tenant_ids=frozenset(),
        )

    pending_payments = tuple(
        p
        for p in active_payments
        if p.status == Payment.Status.PENDING_VERIFICATION and p.log_index is None
    )
    suppressed_log_indices = frozenset(
        p.log_index for p in active_payments if p.log_index is not None
    )
    suppressed_tenant_ids = frozenset(
        p.tenant_id for p in unindexed_suppressive if p.tenant_id is not None
    )
    return _TxhashPaymentClassification(
        skip_entire_tx=False,
        pending_payments=pending_payments,
        suppressed_log_indices=suppressed_log_indices,
        suppressed_tenant_ids=suppressed_tenant_ids,
    )


def _has_uncovered_discovered_log(
    discovered_logs: list[_DiscoveredLog],
    classification: _TxhashPaymentClassification,
    address_owners: dict[str, "Tenant"],
) -> bool:
    for entry in discovered_logs:
        if entry.log_index in classification.suppressed_log_indices:
            continue
        if entry.to_address is not None:
            owner_tenant = address_owners.get(entry.to_address)
            if (
                owner_tenant is not None
                and owner_tenant.id in classification.suppressed_tenant_ids
            ):
                continue
        return True
    return False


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
            is_retired=is_retired,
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
                classification = _classify_txhash_payments(active_rows)
                if (
                    classification.skip_entire_tx
                    or bool(classification.pending_payments)
                    or owner_tenant.id in classification.suppressed_tenant_ids
                    or transfer.log_index in classification.suppressed_log_indices
                    or any(p.external_id == external_id for p in active_rows)
                ):
                    continue

                create_needs_review_crypto_payment(
                    tenant=owner_tenant,
                    txhash=txhash,
                    log_index=transfer.log_index,
                    amount_usd=transfer.amount_usd,
                    raw_metadata=meta,
                    notify=(_get_unasserted_alert_grace_minutes() <= 0),
                )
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
    for txhash, discovered_logs in grouped.items():
        active_payments = _find_matching_active_payments(txhash)
        classification = _classify_txhash_payments(active_payments)
        if classification.skip_entire_tx:
            continue

        if classification.pending_payments:
            for pending_payment in classification.pending_payments:
                routing = verify_crypto_payment(
                    payment=pending_payment,
                    verifier=verifier,
                )
                if not routing.already_resolved and not routing.resolved:
                    outcome_name = (
                        routing.outcome.value if routing.outcome else "UNKNOWN"
                    )
                    raise _TransientSweepError(
                        f"Transient 2-of-2 receipt verification outcome "
                        f"{outcome_name} for {txhash}"
                    )
                if routing.resolved:
                    captured += 1 + len(routing.created_payments)

            active_payments = _find_matching_active_payments(txhash)
            classification = _classify_txhash_payments(active_payments)
            if classification.skip_entire_tx:
                continue

        if not _has_uncovered_discovered_log(
            discovered_logs, classification, address_owners
        ):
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


def _get_unasserted_alert_grace_minutes() -> int:
    return max(
        0,
        int(getattr(settings, "UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES", 10)),
    )


def _pending_unasserted_alert_queryset(*, cutoff: datetime):
    return (
        Payment.objects.filter(
            provider=CRYPTO_PROVIDER,
            status=Payment.Status.NEEDS_REVIEW,
            order__isnull=True,
            claimed_by__isnull=True,
            created_at__lte=cutoff,
        )
        .filter(
            Q(raw_metadata__unasserted=True)
            | Q(raw_metadata__review_reason=ReviewReason.UNASSERTED.value)
        )
        .filter(
            ~Q(raw_metadata__has_key="unasserted_alert_sent_at")
            | Q(raw_metadata__unasserted_alert_sent_at__isnull=True)
        )
    )


def _is_eligible_for_delayed_unasserted_alert(
    payment: Payment, *, cutoff: datetime
) -> bool:
    meta = payment.raw_metadata if isinstance(payment.raw_metadata, dict) else {}
    return bool(
        payment.provider == CRYPTO_PROVIDER
        and payment.status == Payment.Status.NEEDS_REVIEW
        and payment.order_id is None
        and payment.claimed_by_id is None
        and payment.created_at <= cutoff
        and (
            meta.get("unasserted") is True
            or meta.get("review_reason") == ReviewReason.UNASSERTED.value
        )
        and not meta.get("unasserted_alert_sent_at")
    )


def _dispatch_unasserted_deposit_alerts(*, now: datetime) -> int:
    """
    Dispatch teacher NEEDS_REVIEW notifications and emails for unasserted crypto
    deposits that remain unclaimed after UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES.
    Idempotent under row-level locking via raw_metadata['unasserted_alert_sent_at'].
    """
    grace_minutes = _get_unasserted_alert_grace_minutes()
    cutoff = now - timedelta(minutes=grace_minutes)
    candidate_ids = list(
        _pending_unasserted_alert_queryset(cutoff=cutoff)
        .order_by("created_at", "id")
        .values_list("id", flat=True)
    )
    alerted = 0
    for payment_id in candidate_ids:
        try:
            with transaction.atomic():
                locked_payment = (
                    Payment.objects.select_for_update().filter(pk=payment_id).first()
                )
                if (
                    locked_payment is None
                    or not _is_eligible_for_delayed_unasserted_alert(
                        locked_payment, cutoff=cutoff
                    )
                ):
                    continue

                meta = dict(locked_payment.raw_metadata or {})
                meta["unasserted_alert_sent_at"] = now.isoformat()
                locked_payment.raw_metadata = meta
                locked_payment.save(update_fields=["raw_metadata"])
                schedule_topup_needs_review_notification(payment=locked_payment)
                alerted += 1
        except Exception:
            logger.exception(
                "Delayed unasserted alert dispatch failed for Payment #%s.",
                payment_id,
            )
    return alerted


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
    config: _SweepConfig,
    current_time: datetime,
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
        cold_start_block = max(0, safe_block - config.lookback_blocks)
        if cold_start_block > 0:
            with transaction.atomic():
                BlockchainScanState.objects.filter(
                    provider=CRYPTO_PROVIDER,
                    last_scanned_block=0,
                ).update(last_scanned_block=cold_start_block)
            state.last_scanned_block = cold_start_block

    address_owners = _collect_monitored_address_owners(now=current_time)
    monitored_addresses = _to_eip55_address_set(address_owners)
    from_block = state.last_scanned_block + 1
    started_at = monotonic()

    if from_block > safe_block:
        fallback_block_time = (
            state.last_scanned_block_time
            if state.last_scanned_block_time is not None
            else (client.get_block_timestamp(state.last_scanned_block) or current_time)
        )
        _record_scan_chunk_progress(
            state=state,
            last_scanned_block=state.last_scanned_block,
            last_scanned_block_time=fallback_block_time,
        )
        return 0

    effective_chunk_size = config.chunk_size
    captured = 0
    while from_block <= safe_block:
        if monotonic() - started_at >= config.max_duration_seconds:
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
            if attempted_span <= config.min_chunk_size:
                raise
            effective_chunk_size = max(config.min_chunk_size, attempted_span // 2)
            continue

        captured += _process_discovered_chunk_logs(
            raw_logs=raw_logs,
            verifier=verifier,
            monitored_addresses=monitored_addresses,
            address_owners=address_owners,
            dust_threshold=config.dust_threshold,
        )
        block_time = client.get_block_timestamp(to_block) or current_time
        _record_scan_chunk_progress(
            state=state,
            last_scanned_block=to_block,
            last_scanned_block_time=block_time,
        )
        from_block = to_block + 1

    return captured


def _build_sweep_config(
    *,
    chunk_size: Optional[int],
    max_duration_seconds: Optional[float],
) -> _SweepConfig:
    resolved_chunk = max(
        1,
        int(
            chunk_size
            if chunk_size is not None
            else getattr(settings, "BSC_SCAN_CHUNK_SIZE", 500)
        ),
    )
    resolved_min_chunk = max(1, int(getattr(settings, "BSC_SCAN_MIN_CHUNK_SIZE", 10)))
    resolved_duration = float(
        max_duration_seconds
        if max_duration_seconds is not None
        else getattr(settings, "BSC_SCAN_MAX_DURATION_SECONDS", 45)
    )
    dust_threshold = Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00"))))
    lookback_blocks = int(getattr(settings, "BSC_INITIAL_LOOKBACK_BLOCKS", 200))
    return _SweepConfig(
        chunk_size=resolved_chunk,
        min_chunk_size=resolved_min_chunk,
        max_duration_seconds=resolved_duration,
        dust_threshold=dust_threshold,
        lookback_blocks=lookback_blocks,
    )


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
    grace_minutes = _get_unasserted_alert_grace_minutes()
    has_pending_unasserted_alerts = _pending_unasserted_alert_queryset(
        cutoff=current_time - timedelta(minutes=grace_minutes)
    ).exists()
    if (
        not has_enabled_tenant
        and not has_stuck_payments
        and not has_pending_unasserted_alerts
    ):
        return 0

    lease = _acquire_sweeper_lease(now=current_time)
    if lease is None:
        return 0

    state, lease_until = lease
    active_client = (
        client
        if client is not None
        else (verifier.client if verifier is not None else BscRpcClient())
    )
    active_verifier = (
        verifier if verifier is not None else BscTransferVerifier(client=active_client)
    )
    config = _build_sweep_config(
        chunk_size=chunk_size,
        max_duration_seconds=max_duration_seconds,
    )

    processed_count = 0
    try:
        if has_enabled_tenant:
            try:
                processed_count += _sweep_finalized_range(
                    state=state,
                    client=active_client,
                    verifier=active_verifier,
                    config=config,
                    current_time=current_time,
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
        alert_now = now if now is not None else timezone.now()
        processed_count += _dispatch_unasserted_deposit_alerts(now=alert_now)
        return processed_count
    finally:
        _release_sweeper_lease(lease_until=lease_until)
