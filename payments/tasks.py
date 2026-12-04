import logging
import smtplib
from datetime import timedelta

import requests
from anymail.exceptions import AnymailAPIError
from celery import shared_task
from celery.exceptions import OperationalError as CeleryOperationalError
from celery.exceptions import Retry as CeleryRetry
from celery.exceptions import TimeoutError as CeleryTimeoutError
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError

from payments import emails
from payments.models import Order, Payment, PaymentAddress, Payout

logger = logging.getLogger(__name__)

BROKER_UNAVAILABLE_ERRORS = (
    KombuOperationalError,
    RedisError,
    CeleryOperationalError,
    CeleryTimeoutError,
    ConnectionError,
    TimeoutError,
)
BROKER_DOWN_SYNC_RPC_TIMEOUT_SECONDS = 3.5

TRANSIENT_EMAIL_ERRORS = (
    smtplib.SMTPException,
    ConnectionError,
    TimeoutError,
    OSError,
    requests.exceptions.RequestException,
    AnymailAPIError,
)


def is_transient_email_error(exc: Exception) -> bool:
    """Determine whether an email error is temporary and safe to retry."""
    if isinstance(exc, AnymailAPIError):
        return getattr(exc, "status_code", None) in (429, 500, 502, 503, 504)
    if isinstance(exc, TRANSIENT_EMAIL_ERRORS):
        return True
    return False


def _execute_payment_email_task(task, send_fn, label: str, entity_id: int) -> bool:
    try:
        return send_fn()
    except TRANSIENT_EMAIL_ERRORS as exc:
        if isinstance(exc, AnymailAPIError) and not is_transient_email_error(exc):
            raise
        logger.exception(
            "Transient error sending %s for #%s. Retrying...",
            label,
            entity_id,
        )
        raise task.retry(exc=exc)


def _safe_enqueue_payment_email(celery_task, label: str, *args) -> None:
    try:
        celery_task.delay(*args)
    except Exception:
        logger.exception("Failed to enqueue %s task (args=%s)", label, args)


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_receiving_address_change_alert_task",
)
def send_receiving_address_change_alert_task(self, payment_address_id: int) -> bool:
    """Async task to dispatch security alert email when a receiving address change is scheduled."""
    try:
        payment_address = PaymentAddress.objects.select_related(
            "tenant__teacher_profile__user"
        ).get(pk=payment_address_id)
    except PaymentAddress.DoesNotExist:
        logger.warning(
            "PaymentAddress #%s not found; skipping security alert email.",
            payment_address_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_receiving_address_change_alert_email(payment_address),
        "receiving address security alert",
        payment_address_id,
    )


def safe_send_receiving_address_change_alert(payment_address_id: int) -> None:
    """Safely enqueue receiving address security alert email without blocking HTTP responses."""
    _safe_enqueue_payment_email(
        send_receiving_address_change_alert_task,
        "receiving address security alert",
        payment_address_id,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_claim_alert_task",
)
def send_topup_claim_alert_task(self, order_id: int) -> bool:
    """Async task to alert the teacher when a student submits a top-up payment claim."""
    try:
        order = Order.objects.select_related(
            "tenant__teacher_profile__user",
            "student",
        ).get(pk=order_id)
    except Order.DoesNotExist:
        logger.warning(
            "Order #%s not found; skipping top-up claim alert email.",
            order_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_claim_alert_email(order),
        "top-up claim alert",
        order_id,
    )


def safe_send_topup_claim_alert(order_id: int) -> None:
    """Safely enqueue top-up claim alert email without blocking HTTP responses."""
    _safe_enqueue_payment_email(
        send_topup_claim_alert_task,
        "top-up claim alert",
        order_id,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_credited_email_task",
)
def send_topup_credited_email_task(self, payment_id: int) -> bool:
    """Async task to send deposit credited receipt email to the student."""
    try:
        payment = Payment.objects.select_related(
            "tenant",
            "order__student",
            "claimed_by",
        ).get(pk=payment_id)
    except Payment.DoesNotExist:
        logger.warning(
            "Payment #%s not found; skipping top-up credited email.",
            payment_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_credited_email(payment),
        "top-up credited email",
        payment_id,
    )


def safe_send_topup_credited_email(payment_id: int) -> None:
    """Safely enqueue top-up credited receipt email without blocking HTTP responses."""
    _safe_enqueue_payment_email(
        send_topup_credited_email_task,
        "top-up credited email",
        payment_id,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_needs_review_email_task",
)
def send_topup_needs_review_email_task(
    self, payment_id: int, review_reason: str = ""
) -> bool:
    """Async task to alert the teacher when a crypto deposit requires manual review."""
    try:
        payment = Payment.objects.select_related(
            "tenant__teacher_profile__user",
            "order__student",
            "claimed_by",
        ).get(pk=payment_id)
    except Payment.DoesNotExist:
        logger.warning(
            "Payment #%s not found; skipping top-up needs-review email.",
            payment_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_needs_review_email(
            payment, review_reason=review_reason
        ),
        "top-up needs-review email",
        payment_id,
    )


def safe_send_topup_needs_review_email(
    payment_id: int, review_reason: str = ""
) -> None:
    """Safely enqueue top-up needs-review teacher alert email."""
    _safe_enqueue_payment_email(
        send_topup_needs_review_email_task,
        "top-up needs-review email",
        payment_id,
        review_reason,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_security_alert_email_task",
)
def send_topup_security_alert_email_task(
    self,
    tenant_id: int,
    student_id: int,
    order_id: int | None,
    txhash: str,
) -> bool:
    """Async task to alert the teacher when a duplicate/replayed TXID submission occurs."""
    from django.contrib.auth import get_user_model

    from accounts.models import Tenant

    UserModel = get_user_model()
    tenant = (
        Tenant.objects.select_related("teacher_profile__user")
        .filter(pk=tenant_id)
        .first()
    )
    student = UserModel.objects.filter(pk=student_id).first()
    if tenant is None or student is None:
        logger.warning(
            "Tenant #%s or Student #%s not found; skipping top-up security alert email.",
            tenant_id,
            student_id,
        )
        return False
    order = Order.objects.filter(pk=order_id).first() if order_id is not None else None

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_security_alert_email(
            tenant=tenant,
            student=student,
            order=order,
            txhash=txhash,
        ),
        "top-up security alert email",
        order_id or student_id,
    )


def safe_send_topup_security_alert_email(
    tenant_id: int,
    student_id: int,
    order_id: int | None,
    txhash: str,
) -> None:
    """Safely enqueue top-up duplicate TXID security alert email."""
    _safe_enqueue_payment_email(
        send_topup_security_alert_email_task,
        "top-up security alert email",
        tenant_id,
        student_id,
        order_id,
        txhash,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_rejected_email_task",
)
def send_topup_rejected_email_task(self, payment_id: int, reason: str = "") -> bool:
    """Async task to notify the student when a deposit review is rejected."""
    try:
        payment = Payment.objects.select_related(
            "tenant",
            "order__student",
            "claimed_by",
        ).get(pk=payment_id)
    except Payment.DoesNotExist:
        logger.warning(
            "Payment #%s not found; skipping top-up rejected email.",
            payment_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_rejected_email(payment, reason=reason),
        "top-up rejected email",
        payment_id,
    )


def safe_send_topup_rejected_email(payment_id: int, reason: str = "") -> None:
    """Safely enqueue top-up rejected student notification email."""
    _safe_enqueue_payment_email(
        send_topup_rejected_email_task,
        "top-up rejected email",
        payment_id,
        reason,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_topup_claim_declined_email_task",
)
def send_topup_claim_declined_email_task(self, order_id: int) -> bool:
    """Async task to notify the student when a manual Payment Claim is declined."""
    try:
        order = Order.objects.select_related("tenant", "student").get(pk=order_id)
    except Order.DoesNotExist:
        logger.warning(
            "Order #%s not found; skipping top-up claim declined email.",
            order_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_topup_claim_declined_email(order),
        "top-up claim declined email",
        order_id,
    )


def safe_send_topup_claim_declined_email(order_id: int) -> None:
    """Safely enqueue top-up claim declined student notification email."""
    _safe_enqueue_payment_email(
        send_topup_claim_declined_email_task,
        "top-up claim declined email",
        order_id,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_payout_confirmation_email_task",
)
def send_payout_confirmation_email_task(
    self,
    payout_id: int,
    raw_token: str,
    confirmation_hours: int = 24,
) -> bool:
    """Async task to dispatch Stage 1 payout confirmation email."""
    try:
        payout = Payout.objects.select_related("tenant", "student").get(pk=payout_id)
    except Payout.DoesNotExist:
        logger.warning(
            "Payout #%s not found; skipping payout confirmation email.",
            payout_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_payout_confirmation_email(
            payout,
            raw_token,
            confirmation_hours=confirmation_hours,
        ),
        "payout confirmation email",
        payout_id,
    )


def safe_send_payout_confirmation_email(
    payout_id: int,
    raw_token: str,
    confirmation_hours: int = 24,
) -> None:
    """Safely enqueue payout confirmation email without blocking HTTP responses."""
    _safe_enqueue_payment_email(
        send_payout_confirmation_email_task,
        "payout confirmation email",
        payout_id,
        raw_token,
        confirmation_hours,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_payout_status_email_task",
)
def send_payout_status_email_task(
    self,
    payout_id: int,
    status: str,
    reason: str = "",
) -> bool:
    """Async task to dispatch payout status update email to the student."""
    try:
        payout = Payout.objects.select_related("tenant", "student").get(pk=payout_id)
    except Payout.DoesNotExist:
        logger.warning(
            "Payout #%s not found; skipping payout status email.",
            payout_id,
        )
        return False

    return _execute_payment_email_task(
        self,
        lambda: emails.send_payout_status_email(payout, status=status, reason=reason),
        "payout status email",
        payout_id,
    )


def safe_send_payout_status_email(
    payout_id: int,
    status: str,
    reason: str = "",
) -> None:
    """Safely enqueue payout status email without blocking HTTP responses."""
    _safe_enqueue_payment_email(
        send_payout_status_email_task,
        "payout status email",
        payout_id,
        status,
        reason,
    )


@shared_task(name="payments.tasks.expire_payout_tokens_task")
def expire_payout_tokens_task() -> int:
    """
    Hourly Celery Beat periodic task that sweeps unconfirmed payouts in PENDING_CONFIRMATION status
    whose confirmation token has expired (confirmation_expires_at <= now()).
    Transitions them to EXPIRED.
    Returns the count of expired payouts.
    """
    now = timezone.now()
    logger.info("Starting hourly payout token expiration task sweep.")

    with transaction.atomic():
        expired_count = Payout.objects.filter(
            status=Payout.Status.PENDING_CONFIRMATION,
            confirmation_expires_at__lte=now,
        ).update(status=Payout.Status.EXPIRED)

    logger.info(
        "Payout token expiration sweep completed: %d payouts transitioned to EXPIRED.",
        expired_count,
    )
    return expired_count


@shared_task(name="payments.tasks.expire_orders_task")
def expire_orders_task() -> int:
    """
    Hourly Celery Beat periodic task that sweeps pending orders whose expiry deadline has passed
    (expires_at <= now()).
    Transitions them to EXPIRED.
    Returns the count of expired orders.
    """
    from payments.services import ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES

    now = timezone.now()
    logger.info("Starting hourly order expiration task sweep.")

    protected_order_ids = Payment.objects.filter(
        order_id__isnull=False,
        status__in=ACTIVE_ORDER_LOCKING_PAYMENT_STATUSES,
    ).values("order_id")

    with transaction.atomic():
        expired_count = (
            Order.objects.filter(
                status=Order.Status.PENDING,
                expires_at__lte=now,
            )
            .exclude(id__in=protected_order_ids)
            .update(status=Order.Status.EXPIRED)
        )

    logger.info(
        "Order expiration sweep completed: %d orders transitioned to EXPIRED.",
        expired_count,
    )
    return expired_count


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
    name="payments.tasks.send_payout_reminder_48h_task",
)
def send_payout_reminder_48h_task(
    self, payout_id: int, reminder_hours: int = 48
) -> bool:
    """Async task to dispatch 48h payout reminder email to the teacher."""
    try:
        payout = Payout.objects.select_related(
            "tenant__teacher_profile__user",
            "student",
        ).get(pk=payout_id)
    except Payout.DoesNotExist:
        logger.warning(
            "Payout #%s not found; skipping 48h payout reminder email.",
            payout_id,
        )
        return False

    try:
        return emails.send_payout_reminder_48h_email(
            payout, reminder_hours=reminder_hours
        )
    except TRANSIENT_EMAIL_ERRORS as exc:
        if isinstance(exc, AnymailAPIError) and not is_transient_email_error(exc):
            raise
        logger.exception(
            "Transient error sending 48h payout reminder for Payout #%s. Retrying...",
            payout_id,
        )
        raise self.retry(exc=exc)


def safe_send_payout_reminder_48h(payout_id: int, reminder_hours: int = 48) -> None:
    """Safely enqueue 48h payout reminder email without blocking."""
    try:
        send_payout_reminder_48h_task.delay(payout_id, reminder_hours)
    except Exception:
        logger.exception(
            "Failed to enqueue 48h payout reminder task for Payout #%s",
            payout_id,
        )


@shared_task(name="payments.tasks.payout_reminder_task")
def payout_reminder_task() -> int:
    """
    Periodic Celery Beat task running every 6 hours.
    Queries payouts in REQUESTED status where:
      confirmation_used_at <= now() - timedelta(hours=settings.PAYOUT_REMINDER_HOURS)
      and reminder_48h_sent_at__isnull=True.
    Sends reminder email to the tenant's teacher and marks reminder_48h_sent_at = now().
    Returns the count of reminder alerts sent.
    """
    now = timezone.now()
    reminder_hours = getattr(settings, "PAYOUT_REMINDER_HOURS", 48)
    cutoff = now - timedelta(hours=reminder_hours)
    logger.info("Starting payout reminder task sweep (cutoff=%s).", cutoff)

    payouts = (
        Payout.objects.filter(
            status=Payout.Status.REQUESTED,
            confirmation_used_at__lte=cutoff,
            reminder_48h_sent_at__isnull=True,
        )
        .select_related("tenant__teacher_profile__user", "student")
        .order_by("id")
    )

    reminded_count = 0

    for payout in payouts:
        teacher_user = payout.tenant.teacher_profile.user
        enqueued = False

        with transaction.atomic():
            locked_payout = Payout.objects.select_for_update().get(pk=payout.pk)
            if (
                locked_payout.status == Payout.Status.REQUESTED
                and locked_payout.reminder_48h_sent_at is None
            ):
                locked_payout.reminder_48h_sent_at = now
                locked_payout.save(update_fields=["reminder_48h_sent_at"])
                transaction.on_commit(
                    lambda pid=locked_payout.id, hrs=reminder_hours: safe_send_payout_reminder_48h(
                        pid, hrs
                    )
                )
                enqueued = True

        if enqueued:
            reminded_count += 1
            logger.info(
                "Payout reminder scheduled: payout_id=%s teacher_id=%s",
                payout.id,
                teacher_user.id,
            )

    logger.info(
        "Payout reminder task sweep completed: %d reminders sent.",
        reminded_count,
    )
    return reminded_count


@shared_task(name="payments.tasks.activate_pending_tenant_accounts_task")
def activate_pending_tenant_accounts_task() -> int:
    """
    Hourly Celery Beat periodic task that promotes matured PENDING_ACTIVATION
    receiving addresses (activates_at <= now()) to ACTIVE.
    Retires any prior ACTIVE address for that (tenant, provider) *before*
    promoting the pending address inside transaction.atomic() with row locks
    to satisfy the unique_active_tenant_provider_address constraint.
    """
    from payments.services import lock_tenant_payment_addresses

    now = timezone.now()
    logger.info("Starting hourly pending receiving address activation sweep.")

    candidates = list(
        PaymentAddress.objects.filter(
            status=PaymentAddress.Status.PENDING_ACTIVATION,
            activates_at__lte=now,
        )
        .values_list("id", "tenant_id", "provider")
        .order_by("id")
    )

    activated_count = 0
    for pending_id, tenant_id, provider in candidates:
        with transaction.atomic():
            scoped_addresses = lock_tenant_payment_addresses(
                tenant_id=tenant_id,
                provider=provider,
            )
            pending_addr = next(
                (addr for addr in scoped_addresses if addr.id == pending_id),
                None,
            )
            if (
                pending_addr is None
                or pending_addr.status != PaymentAddress.Status.PENDING_ACTIVATION
                or (pending_addr.activates_at and pending_addr.activates_at > now)
            ):
                continue

            # Retire any existing ACTIVE address BEFORE promoting the pending one.
            for active_addr in scoped_addresses:
                if (
                    active_addr.id != pending_addr.id
                    and active_addr.status == PaymentAddress.Status.ACTIVE
                ):
                    active_addr.status = PaymentAddress.Status.RETIRED
                    active_addr.retired_at = now
                    active_addr.save(update_fields=["status", "retired_at"])

            pending_addr.status = PaymentAddress.Status.ACTIVE
            pending_addr.save(update_fields=["status"])
            activated_count += 1

            logger.info(
                "Activated receiving address: address_id=%s tenant_id=%s provider=%s",
                pending_addr.id,
                tenant_id,
                provider,
            )

    logger.info(
        "Pending receiving address activation sweep completed: %d addresses activated.",
        activated_count,
    )
    return activated_count


@shared_task(
    bind=True,
    max_retries=None,
    name="payments.tasks.verify_txid_payment_task",
)
def verify_txid_payment_task(self, payment_id: int) -> str:
    """
    Execute dual-node BSC verification idempotently on a PENDING_VERIFICATION
    crypto_usdt Payment under Order -> Payment -> Wallet locking, enforcing
    separated retry and timeout escalation windows.
    """
    from payments.providers.crypto_usdt.services import process_txid_verification

    outcome = process_txid_verification(
        payment_id=payment_id,
        retry_count=self.request.retries,
    )
    if outcome.should_retry:
        raise self.retry(countdown=outcome.retry_countdown)
    return outcome.status_label


def _run_broker_down_sync_fallback(payment_id: int) -> None:
    """
    Execute a single short-timeout (3-4s) synchronous verification attempt when
    the Celery broker is unreachable, leaving PENDING_VERIFICATION intact on
    transient or timeout outcomes for sweeper recovery.
    """
    from payments.providers.crypto_usdt.rpc import BscRpcClient
    from payments.providers.crypto_usdt.services import process_txid_verification
    from payments.providers.crypto_usdt.verifier import BscTransferVerifier

    fallback_verifier = BscTransferVerifier(
        client=BscRpcClient(timeout=BROKER_DOWN_SYNC_RPC_TIMEOUT_SECONDS)
    )
    try:
        outcome = process_txid_verification(
            payment_id=payment_id,
            verifier=fallback_verifier,
            apply_timeout_escalation=False,
        )
        if outcome.status_label in (
            "not_found",
            "unfinalized",
            "node_divergence",
            "rpc_unavailable",
        ):
            logger.info(
                "Broker-down sync fallback left Payment #%s in PENDING_VERIFICATION "
                "(outcome=%s) for sweeper recovery.",
                payment_id,
                outcome.status_label,
            )
    except Exception:
        logger.exception(
            "Broker-down sync fallback failed for Payment #%s; leaving in PENDING_VERIFICATION.",
            payment_id,
        )


def safe_enqueue_txid_verification(payment_id: int) -> None:
    """
    Enqueue async TXID verification on Celery; fall back to one short-timeout
    synchronous attempt if the Celery broker or Redis is unavailable.
    """
    try:
        verify_txid_payment_task.delay(payment_id)
    except CeleryRetry:
        if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
            logger.debug(
                "Eager Celery execution requested retry for Payment #%s; keeping PENDING_VERIFICATION.",
                payment_id,
            )
            return
        raise
    except BROKER_UNAVAILABLE_ERRORS as exc:
        logger.warning(
            "Celery broker unavailable while enqueuing verify_txid_payment_task for Payment #%s "
            "(%s: %s); running short-timeout synchronous fallback.",
            payment_id,
            type(exc).__name__,
            exc,
        )
        _run_broker_down_sync_fallback(payment_id)


@shared_task(name="payments.tasks.scan_finalized_blocks_task")
def scan_finalized_blocks_task() -> int:
    """
    Periodic 60-second Celery Beat task sweeping finalized BSC blocks for
    BEP-20 USDT transfers and recovering stuck PENDING_VERIFICATION payments.
    """
    from payments.providers.crypto_usdt.sweeper import scan_finalized_blocks

    return scan_finalized_blocks()
