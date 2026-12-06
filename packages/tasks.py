import logging
from datetime import timedelta
from decimal import Decimal

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from notifications.models import Notification
from notifications.services import create_and_send_notification
from packages import emails
from packages.models import StudentPackage
from wallet.models import LedgerEntry, Wallet
from wallet.services import consume_package_funds

logger = logging.getLogger(__name__)


@shared_task(name="packages.tasks.expire_packages_task")
def expire_packages_task(now=None) -> int:
    """
    Hourly Celery Beat task that transitions ACTIVE packages whose effective_expires_at
    has passed to EXPIRED under Wallet -> StudentPackage lock, preserving active
    credit holds (reserved_credits / reserved_amount).
    """
    current_time = now or timezone.now()
    candidates = list(
        StudentPackage.objects.filter(
            status=StudentPackage.Status.ACTIVE,
            expires_at__isnull=False,
            expires_at__lte=current_time,
        )
        .order_by("id")
        .values_list("id", "tenant_id", "student_id", "currency")
    )
    if not candidates:
        return 0

    expired_count = 0
    for pkg_id, tenant_id, student_id, currency in candidates:
        try:
            with transaction.atomic():
                wallet = (
                    Wallet.objects.select_for_update()
                    .filter(
                        tenant_id=tenant_id,
                        user_id=student_id,
                        currency=currency,
                    )
                    .first()
                )
                if wallet is None:
                    continue

                locked_pkg = (
                    StudentPackage.objects.select_for_update().filter(pk=pkg_id).first()
                )
                if (
                    locked_pkg is None
                    or locked_pkg.status != StudentPackage.Status.ACTIVE
                    or locked_pkg.effective_expires_at is None
                    or locked_pkg.effective_expires_at > current_time
                ):
                    continue

                locked_pkg.status = StudentPackage.Status.EXPIRED
                locked_pkg.save(update_fields=["status", "updated_at"])
                expired_count += 1
        except Exception:
            logger.exception("Failed to expire StudentPackage #%s.", pkg_id)

    logger.info(
        "Package expiration sweep completed: %d package(s) marked EXPIRED.",
        expired_count,
    )
    return expired_count


@shared_task(name="packages.tasks.package_expiry_warning_task")
def package_expiry_warning_task(now=None) -> int:
    """
    Daily Celery Beat task that sends deduplicated upcoming-expiration warnings
    (in-app notification + email) for ACTIVE packages with available credits within
    PACKAGE_EXPIRY_WARNING_DAYS of expires_at, stamping expiry_warning_sent_at.
    """
    current_time = now or timezone.now()
    warning_days = int(getattr(settings, "PACKAGE_EXPIRY_WARNING_DAYS", 7))
    cutoff = current_time + timedelta(days=warning_days)

    candidate_ids = list(
        StudentPackage.objects.filter(
            status=StudentPackage.Status.ACTIVE,
            expires_at__isnull=False,
            expires_at__gt=current_time,
            expires_at__lte=cutoff,
            expiry_warning_sent_at__isnull=True,
            used_credits__lt=F("total_credits") - F("reserved_credits"),
        )
        .order_by("id")
        .values_list("id", flat=True)
    )
    if not candidate_ids:
        return 0

    sent_count = 0
    for pkg_id in candidate_ids:
        try:
            warned_pkg = None
            with transaction.atomic():
                locked_pkg = (
                    StudentPackage.objects.select_for_update(of=("self",))
                    .select_related("student", "teacher__user", "tenant")
                    .filter(pk=pkg_id)
                    .first()
                )
                if (
                    locked_pkg is None
                    or locked_pkg.status != StudentPackage.Status.ACTIVE
                    or locked_pkg.available_credits <= 0
                    or locked_pkg.expiry_warning_sent_at is not None
                    or locked_pkg.expires_at is None
                    or locked_pkg.expires_at <= current_time
                    or locked_pkg.expires_at > cutoff
                ):
                    continue

                locked_pkg.expiry_warning_sent_at = current_time
                locked_pkg.save(update_fields=["expiry_warning_sent_at", "updated_at"])

                remaining_seconds = max(
                    (locked_pkg.expires_at - current_time).total_seconds(), 0
                )
                days_remaining = max(1, int((remaining_seconds + 86399) // 86400))

                create_and_send_notification(
                    recipient=locked_pkg.student,
                    event_type=Notification.EventType.PACKAGE_EXPIRY_WARNING,
                    level=Notification.Level.WARNING,
                    title="Package Expiring Soon",
                    message=(
                        f"Your {locked_pkg.title} package has "
                        f"{locked_pkg.available_credits} unused credit(s) expiring "
                        f"in {days_remaining} day(s)."
                    ),
                    action_url=reverse("booking:student_booking"),
                    metadata={
                        "student_package_id": locked_pkg.id,
                        "expires_at": locked_pkg.expires_at.isoformat(),
                        "dedup_key": (
                            f"package_expiry_warning:{locked_pkg.id}:"
                            f"{int(locked_pkg.expires_at.timestamp())}"
                        ),
                    },
                )
                warned_pkg = locked_pkg

            if warned_pkg is not None:
                emails.send_package_expiry_warning_email(warned_pkg, now=current_time)
                sent_count += 1
        except Exception:
            logger.exception(
                "Failed to send expiry warning for StudentPackage #%s.", pkg_id
            )

    logger.info(
        "Package expiry warning sweep completed: %d warning(s) dispatched.",
        sent_count,
    )
    return sent_count


@shared_task(name="packages.tasks.forfeit_expired_packages_task")
def forfeit_expired_packages_task(now=None) -> int:
    """
    Daily Celery Beat task that settles EXPIRED packages whose effective_expires_at
    passed PACKAGE_EXPIRE_FORFEIT_DAYS ago with reserved_credits == 0 under
    Wallet -> StudentPackage lock, writing PACKAGE_EXPIRE_FORFEIT (skipping $0.00).
    """
    current_time = now or timezone.now()
    forfeit_days = int(getattr(settings, "PACKAGE_EXPIRE_FORFEIT_DAYS", 30))
    cutoff = current_time - timedelta(days=forfeit_days)

    candidates = list(
        StudentPackage.objects.filter(
            status=StudentPackage.Status.EXPIRED,
            forfeited_at__isnull=True,
            reserved_credits=0,
            expires_at__isnull=False,
            expires_at__lte=cutoff,
        )
        .order_by("id")
        .values_list("id", "tenant_id", "student_id", "currency")
    )
    if not candidates:
        return 0

    forfeited_count = 0
    for pkg_id, tenant_id, student_id, currency in candidates:
        try:
            with transaction.atomic():
                locked_wallet = (
                    Wallet.objects.select_for_update()
                    .filter(
                        tenant_id=tenant_id,
                        user_id=student_id,
                        currency=currency,
                    )
                    .first()
                )
                if locked_wallet is None:
                    continue

                locked_pkg = (
                    StudentPackage.objects.select_for_update().filter(pk=pkg_id).first()
                )
                if (
                    locked_pkg is None
                    or locked_pkg.status != StudentPackage.Status.EXPIRED
                    or locked_pkg.forfeited_at is not None
                    or locked_pkg.reserved_credits != 0
                    or locked_pkg.effective_expires_at is None
                    or locked_pkg.effective_expires_at > cutoff
                ):
                    continue

                remaining = locked_pkg.remaining_value
                if remaining > Decimal("0.00"):
                    consume_package_funds(
                        locked_wallet,
                        remaining,
                        idempotency_key=f"tenant:{tenant_id}:package:{locked_pkg.id}:forfeit",
                        description=f"Expired package settlement: {locked_pkg.title}",
                        entry_type=LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
                        metadata={
                            "package_id": locked_pkg.id,
                            "reference_id": f"package_{locked_pkg.id}",
                        },
                        emit_ws_event=True,
                    )

                locked_pkg.forfeited_amount = (
                    locked_pkg.forfeited_amount + remaining
                ).quantize(Decimal("0.01"))
                locked_pkg.forfeited_at = current_time
                locked_pkg.save(
                    update_fields=["forfeited_amount", "forfeited_at", "updated_at"]
                )
                forfeited_count += 1
        except Exception:
            logger.exception("Failed to forfeit expired StudentPackage #%s.", pkg_id)

    logger.info(
        "Expired package forfeit sweep completed: %d package(s) forfeited.",
        forfeited_count,
    )
    return forfeited_count
