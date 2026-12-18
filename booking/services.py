import calendar
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import NamedTuple
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from accounts.models import Tenant
from accounts.utils import compute_canonical_email_hash, is_anonymized_email
from packages.exceptions import (
    InsufficientPackageCreditsError,
    PackageBookingHorizonError,
    PackageError,
    PackageExpiredError,
    StudentPackageNotFoundError,
)
from packages.models import StudentPackage
from portfolio.analytics import (
    safe_record_backend_funnel_event,
    safe_record_trial_completed,
)
from portfolio.models import FunnelEvent, TeacherProfile
from wallet.exceptions import (
    CurrencyMismatchError,
    InsufficientBalanceError,
    TenantMismatchError,
    WalletFrozenError,
)
from wallet.models import Wallet
from wallet.services import get_or_create_wallet, reserve_funds, settle_booking

from .models import Booking, RegularAvailability, TrialClaim, WeeklyOverride
from .notifications import (
    notify_booking_expired,
    notify_dispute_opened,
    notify_dispute_resolved,
)

INSTANT_TUTORING_BUFFER = timedelta(hours=1)


class SlotUnavailableError(Exception):
    """Raised when a requested booking slot is no longer available."""

    pass


class DisputeConflictError(Exception):
    """Raised when resolving a dispute conflicts with the booking's current status (HTTP 409)."""

    status_code: int = 409


def expire_stale_bookings(
    teacher=None,
    student=None,
    now=None,
    *,
    trial_claim: TrialClaim | None = None,
    booking_ids: list[int] | None = None,
):
    """
    Finds all PENDING bookings with start_at <= now and transitions them to EXPIRED.
    Optionally scoped by teacher, student, trial_claim, and/or booking_ids.
    Wraps each booking's expiration and hold release in its own atomic transaction
    preserving the TeacherProfile -> Booking -> Wallet lock hierarchy.
    Emits real-time booking_expired notifications to both student and teacher.
    Returns the count of bookings updated.
    """
    if now is None:
        now = timezone.now()

    qs = Booking.objects.filter(
        status=Booking.Status.PENDING,
        start_at__lte=now,
    )
    if teacher is not None:
        qs = qs.filter(teacher=teacher)
    if student is not None:
        qs = qs.filter(student=student)
    if trial_claim is not None:
        qs = qs.filter(trial_claim=trial_claim)
    if booking_ids is not None:
        qs = qs.filter(pk__in=booking_ids)

    candidates = list(qs.order_by("id").values_list("id", "teacher_id"))
    if not candidates:
        return 0

    count = 0
    for booking_id, teacher_id in candidates:
        with transaction.atomic():
            TeacherProfile.objects.select_for_update().filter(pk=teacher_id).first()
            booking = (
                Booking.objects.select_for_update(of=("self",))
                .select_related("student", "teacher__user")
                .filter(
                    pk=booking_id,
                    status=Booking.Status.PENDING,
                    start_at__lte=now,
                )
                .first()
            )
            if booking is None:
                continue

            Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.EXPIRED)
            booking.status = Booking.Status.EXPIRED

            tenant = Tenant.objects.filter(
                teacher_profile_id=booking.teacher_id
            ).first()
            finalize_booking_settlement(
                booking=booking,
                action="release",
                reason=Booking.SettlementReason.EXPIRED_PENDING,
                actor=None,
                tenant=tenant,
            )

            notify_booking_expired(booking)
            count += 1

    return count


def get_availability_windows(teacher, date_val: date):
    """
    Returns a list of (start_time, end_time) tuples representing the
    teacher's available windows on date_val.

    If the teacher is unverified, no windows are published.
    If any WeeklyOverride exists for this date, only override
    windows apply (RegularAvailability is ignored); otherwise RegularAvailability
    for that weekday applies.
    """
    if (
        not teacher
        or not getattr(teacher, "user", None)
        or not getattr(teacher.user, "is_email_verified", False)
    ):
        return []

    # Evaluate overrides in a single database query
    overrides = list(
        WeeklyOverride.objects.filter(teacher=teacher, date=date_val).order_by(
            "start_time"
        )
    )

    if overrides:
        # If marked entirely unavailable on that date, return no windows
        if any(not o.is_available for o in overrides):
            return []
        return [(o.start_time, o.end_time) for o in overrides if o.is_available]

    weekday = date_val.weekday()
    regular_rules = RegularAvailability.objects.filter(
        teacher=teacher, day_of_week=weekday
    ).order_by("start_time")

    return [(r.start_time, r.end_time) for r in regular_rules]


def get_available_start_times(teacher, date_val: date, duration_minutes: int):
    """
    Calculates candidate start times on date_val in teacher's local time,
    accounting for existing bookings, instant tutoring buffer, and slot duration.
    """
    windows = get_availability_windows(teacher, date_val)
    if not windows:
        return []

    teacher_tz = ZoneInfo(teacher.user.timezone)
    duration = timedelta(minutes=duration_minutes)
    now = timezone.now()
    teacher_today = timezone.localtime(now, teacher_tz).date()

    if date_val == teacher_today:
        if not teacher.instant_tutoring_enabled:
            # Same-day bookings are closed entirely
            return []
        threshold = now + INSTANT_TUTORING_BUFFER
    else:
        threshold = now

    aware_windows = [
        (
            datetime.combine(date_val, w_start, tzinfo=teacher_tz),
            datetime.combine(date_val, w_end, tzinfo=teacher_tz),
        )
        for w_start, w_end in windows
    ]

    day_range_start = min(w[0] for w in aware_windows)
    day_range_end = max(w[1] for w in aware_windows)

    existing_bookings = Booking.objects.filter(
        teacher=teacher,
        status__in=[Booking.Status.PENDING, Booking.Status.CONFIRMED],
        start_at__lt=day_range_end,
        end_at__gt=day_range_start,
    ).values_list("start_at", "end_at")

    booked_ranges = list(existing_bookings)

    available_times = []
    step = timedelta(minutes=30)

    for window_start, window_end in aware_windows:
        current_dt = window_start

        while current_dt + duration <= window_end:
            candidate_end = current_dt + duration

            if current_dt > threshold:
                overlaps = any(
                    current_dt < b_end and candidate_end > b_start
                    for b_start, b_end in booked_ranges
                )
                if not overlaps:
                    available_times.append(current_dt)

            current_dt += step

    return sorted(set(available_times))


def get_next_available_slots(
    teacher,
    viewer_tz: ZoneInfo,
    duration_minutes: int,
    *,
    limit: int = 8,
    lookahead_days: int = 14,
) -> list[dict]:
    """
    Return up to `limit` upcoming open slots in `viewer_tz` across the next
    `lookahead_days` using `get_available_start_times` as the single source of truth.
    """
    if (
        not teacher
        or not getattr(teacher, "user", None)
        or not getattr(teacher.user, "is_email_verified", False)
    ):
        return []

    teacher_tz = ZoneInfo(teacher.user.timezone)
    teacher_today = timezone.localtime(timezone.now(), teacher_tz).date()
    duration_delta = timedelta(minutes=duration_minutes)

    collected = []
    seen = set()
    for offset in range(lookahead_days):
        t_day = teacher_today + timedelta(days=offset)
        for slot_start in get_available_start_times(teacher, t_day, duration_minutes):
            if slot_start in seen:
                continue
            seen.add(slot_start)
            local_start = timezone.localtime(slot_start, viewer_tz)
            local_end = timezone.localtime(slot_start + duration_delta, viewer_tz)
            collected.append(
                {
                    "start_at": slot_start,
                    "local_date": local_start.date(),
                    "local_start_time": local_start.time(),
                    "local_end_time": local_end.time(),
                }
            )
            if len(collected) >= limit:
                return collected
    return collected


TRIAL_RESTORING_SETTLEMENT_REASONS = frozenset(
    {
        Booking.SettlementReason.TEACHER_DECLINED,
        Booking.SettlementReason.TEACHER_CANCELLED,
        Booking.SettlementReason.NOT_HELD_TEACHER_FAULT,
        Booking.SettlementReason.EXPIRED_PENDING,
        Booking.SettlementReason.DISPUTE_STUDENT_FAVOR,
        Booking.SettlementReason.DISPUTE_EXPIRED,
    }
)
TRIAL_CONSUMING_SETTLEMENT_REASONS = frozenset(
    {
        Booking.SettlementReason.COMPLETED,
        Booking.SettlementReason.LATE_CANCEL,
        Booking.SettlementReason.STUDENT_ABSENT,
        Booking.SettlementReason.DISPUTE_TEACHER_FAVOR,
    }
)
TRIAL_TIMELY_RESCHEDULE_LIMIT = 1


def is_timely_cancellation(booking: Booking, *, now: datetime | None = None) -> bool:
    """Return True when now falls at or before the free cancellation cutoff (>24h prior to start)."""
    effective_now = now or timezone.now()
    window_hours = int(getattr(settings, "CANCELLATION_WINDOW_HOURS", 24))
    cutoff = booking.start_at - timedelta(hours=window_hours)
    return effective_now <= cutoff


def get_student_trial_email_hash(student) -> str:
    email = (getattr(student, "email", "") or "").strip().lower()
    if is_anonymized_email(email):
        return ""
    return compute_canonical_email_hash(email)


def _acquire_trial_claim_hold(*, tenant: Tenant | None, student) -> TrialClaim | None:
    if tenant is None:
        return None
    email_hash = get_student_trial_email_hash(student)
    if not email_hash:
        return None

    claim = (
        TrialClaim.objects.select_for_update()
        .filter(tenant=tenant, canonical_email_hash=email_hash)
        .first()
    )
    if claim is None:
        return TrialClaim.objects.create(
            tenant=tenant,
            canonical_email_hash=email_hash,
            status=TrialClaim.Status.ACTIVE_HOLD,
            timely_cancel_count=0,
        )

    if (
        claim.status in (TrialClaim.Status.ACTIVE_HOLD, TrialClaim.Status.CONSUMED)
        or claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT
    ):
        raise ValidationError("You are not eligible for a trial lesson.")

    claim.status = TrialClaim.Status.ACTIVE_HOLD
    claim.save(update_fields=["status", "updated_at"])
    return claim


def settle_trial_claim_for_booking(
    booking: Booking,
    *,
    reason: str,
    tenant: Tenant | None = None,
    now: datetime | None = None,
) -> TrialClaim | None:
    """
    Update the TrialClaim associated with a Trial booking atomically on settlement.
    Idempotent per Booking (via Booking.trial_claim_settled) and preserves the
    TeacherProfile -> Booking -> TrialClaim lock hierarchy.
    """
    if booking.lesson_type != Booking.LessonType.TRIAL:
        return None

    if (
        reason != Booking.SettlementReason.STUDENT_CANCELLED
        and reason not in TRIAL_CONSUMING_SETTLEMENT_REASONS
        and reason not in TRIAL_RESTORING_SETTLEMENT_REASONS
    ):
        return None

    if tenant is None:
        tenant = Tenant.objects.filter(teacher_profile_id=booking.teacher_id).first()
    if tenant is None:
        return None

    if getattr(booking, "pk", None) is not None:
        updated = Booking.objects.filter(
            pk=booking.pk, trial_claim_settled=False
        ).update(trial_claim_settled=True)
        if not updated:
            if booking.trial_claim_id is not None:
                return TrialClaim.objects.filter(
                    pk=booking.trial_claim_id, tenant=tenant
                ).first()
            email_hash = get_student_trial_email_hash(booking.student)
            if not email_hash:
                return None
            return TrialClaim.objects.filter(
                tenant=tenant, canonical_email_hash=email_hash
            ).first()
        booking.trial_claim_settled = True

    claim = None
    if booking.trial_claim_id is not None:
        claim = (
            TrialClaim.objects.select_for_update()
            .filter(pk=booking.trial_claim_id, tenant=tenant)
            .first()
        )
    if claim is None:
        email_hash = get_student_trial_email_hash(booking.student)
        if not email_hash:
            return None
        claim = (
            TrialClaim.objects.select_for_update()
            .filter(tenant=tenant, canonical_email_hash=email_hash)
            .first()
        )
        if claim is None:
            claim = TrialClaim.objects.create(
                tenant=tenant,
                canonical_email_hash=email_hash,
                status=TrialClaim.Status.ACTIVE_HOLD,
                timely_cancel_count=0,
            )
        booking.trial_claim = claim
        if getattr(booking, "pk", None) is not None:
            Booking.objects.filter(pk=booking.pk).update(trial_claim=claim)

    if claim.status == TrialClaim.Status.CONSUMED:
        return claim

    effective_now = now or timezone.now()
    if reason == Booking.SettlementReason.STUDENT_CANCELLED:
        if booking.start_at <= effective_now:
            claim.status = (
                TrialClaim.Status.CONSUMED
                if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT
                else TrialClaim.Status.RELEASED
            )
        elif not is_timely_cancellation(booking, now=effective_now):
            claim.status = TrialClaim.Status.CONSUMED
        else:
            claim.timely_cancel_count += 1
            claim.status = (
                TrialClaim.Status.CONSUMED
                if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT
                else TrialClaim.Status.RELEASED
            )
    elif reason in TRIAL_CONSUMING_SETTLEMENT_REASONS:
        claim.status = TrialClaim.Status.CONSUMED
    elif reason in TRIAL_RESTORING_SETTLEMENT_REASONS:
        claim.status = (
            TrialClaim.Status.CONSUMED
            if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT
            else TrialClaim.Status.RELEASED
        )

    claim.save(update_fields=["status", "timely_cancel_count", "updated_at"])
    return claim


def backfill_trial_claims(*, dry_run: bool = False) -> dict[str, int]:
    """
    Idempotently backfill TrialClaim rows and Booking.trial_claim links/flags for
    historical Trial bookings using the active TRIAL_CLAIM_HMAC_KEY.
    """
    counts = {
        "scanned": 0,
        "created_claims": 0,
        "updated_claims": 0,
        "linked_bookings": 0,
        "skipped_settled": 0,
        "skipped_missing_email": 0,
        "skipped_missing_tenant": 0,
    }
    in_flight_statuses = (
        Booking.Status.PENDING,
        Booking.Status.CONFIRMED,
        Booking.Status.DISPUTING,
    )
    tenant_cache: dict[int, Tenant | None] = {}

    with transaction.atomic():
        trial_ids = list(
            Booking.objects.filter(lesson_type=Booking.LessonType.TRIAL)
            .order_by("created_at", "id")
            .values_list("id", flat=True)
        )
        for booking_id in trial_ids:
            counts["scanned"] += 1
            meta = (
                Booking.objects.filter(pk=booking_id)
                .values("teacher_id", "student_id", "trial_claim_settled")
                .first()
            )
            if meta is None:
                continue

            teacher_id = meta["teacher_id"]
            if teacher_id not in tenant_cache:
                tenant_cache[teacher_id] = Tenant.objects.filter(
                    teacher_profile_id=teacher_id
                ).first()
            tenant = tenant_cache[teacher_id]
            if tenant is None:
                counts["skipped_missing_tenant"] += 1
                continue

            TeacherProfile.objects.select_for_update().get(pk=teacher_id)
            booking = (
                Booking.objects.select_for_update()
                .select_related("student")
                .get(pk=booking_id)
            )
            email_hash = get_student_trial_email_hash(booking.student)
            if not email_hash:
                counts["skipped_missing_email"] += 1
                continue

            claim = (
                TrialClaim.objects.select_for_update()
                .filter(tenant=tenant, canonical_email_hash=email_hash)
                .first()
            )
            created_claim = False
            if claim is None:
                claim = TrialClaim.objects.create(
                    tenant=tenant,
                    canonical_email_hash=email_hash,
                    status=TrialClaim.Status.ACTIVE_HOLD,
                    timely_cancel_count=0,
                )
                created_claim = True
                counts["created_claims"] += 1

            booking_changed = False
            if booking.trial_claim_id != claim.id:
                booking.trial_claim = claim
                booking_changed = True
                counts["linked_bookings"] += 1

            if booking.trial_claim_settled:
                if booking_changed:
                    booking.save(update_fields=["trial_claim", "updated_at"])
                counts["skipped_settled"] += 1
                continue

            claim_changed = False
            if booking.status in in_flight_statuses:
                if (
                    claim.status == TrialClaim.Status.RELEASED
                    and claim.timely_cancel_count <= TRIAL_TIMELY_RESCHEDULE_LIMIT
                ):
                    claim.status = TrialClaim.Status.ACTIVE_HOLD
                    claim_changed = True
            else:
                reason = booking.settlement_reason
                has_other_inflight = (
                    Booking.objects.filter(
                        trial_claim=claim,
                        status__in=in_flight_statuses,
                    )
                    .exclude(pk=booking.pk)
                    .exists()
                )
                if (
                    booking.status == Booking.Status.COMPLETED
                    or reason in TRIAL_CONSUMING_SETTLEMENT_REASONS
                ):
                    if claim.status != TrialClaim.Status.CONSUMED:
                        claim.status = TrialClaim.Status.CONSUMED
                        claim_changed = True
                elif reason == Booking.SettlementReason.STUDENT_CANCELLED:
                    if claim.status != TrialClaim.Status.CONSUMED:
                        claim.timely_cancel_count += 1
                        if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT:
                            claim.status = TrialClaim.Status.CONSUMED
                        elif has_other_inflight:
                            claim.status = TrialClaim.Status.ACTIVE_HOLD
                        else:
                            claim.status = TrialClaim.Status.RELEASED
                        claim_changed = True
                elif reason in TRIAL_RESTORING_SETTLEMENT_REASONS or booking.status in (
                    Booking.Status.EXPIRED,
                    Booking.Status.RESOLVED,
                    Booking.Status.CANCELLED,
                ):
                    if claim.status != TrialClaim.Status.CONSUMED:
                        if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT:
                            claim.status = TrialClaim.Status.CONSUMED
                        elif has_other_inflight:
                            claim.status = TrialClaim.Status.ACTIVE_HOLD
                        else:
                            claim.status = TrialClaim.Status.RELEASED
                        claim_changed = True

                booking.trial_claim_settled = True
                booking_changed = True

            if claim_changed:
                claim.save(
                    update_fields=["status", "timely_cancel_count", "updated_at"]
                )
                if not created_claim:
                    counts["updated_claims"] += 1

            if booking_changed:
                booking.save(
                    update_fields=["trial_claim", "trial_claim_settled", "updated_at"]
                )

        if dry_run:
            transaction.set_rollback(True)

    return counts


def finalize_booking_settlement(
    *,
    booking: Booking,
    action: str,
    reason: str,
    actor=None,
    tenant: Tenant | None = None,
    record_non_reserved_reason: bool = True,
) -> None:
    """
    Settle any RESERVED financial hold, persist settlement_reason on free/trial
    bookings, and update the linked TrialClaim atomically.
    """
    if tenant is None:
        tenant = Tenant.objects.filter(teacher_profile_id=booking.teacher_id).first()

    if tenant is not None:
        settle_booking(
            tenant=tenant,
            booking=booking,
            action=action,
            actor=actor,
            reason=reason,
        )

    if (
        record_non_reserved_reason
        and booking.settlement_reason is None
        and (
            booking.payment_status == Booking.PaymentStatus.NOT_REQUIRED
            or booking.lesson_type == Booking.LessonType.TRIAL
        )
    ):
        booking.settlement_reason = reason
        Booking.objects.filter(pk=booking.pk).update(settlement_reason=reason)

    settle_trial_claim_for_booking(booking, reason=reason, tenant=tenant)


def is_trial_eligible(teacher, student) -> bool:
    """
    Returns True if the student is eligible to book a trial lesson with the teacher.
    Enforces settlement-reason rules, the 1-reschedule timely cancellation limit,
    and tenant-scoped canonical-email TrialClaim locks.
    """
    if not teacher or not teacher.offers_trial:
        return False
    if student is None or not getattr(student, "pk", None):
        return False

    expire_stale_bookings(teacher=teacher, student=student)

    student_bookings = Booking.objects.filter(
        student=student,
        teacher=teacher,
    )
    has_blocking_booking = student_bookings.filter(
        Q(
            status__in=[
                Booking.Status.PENDING,
                Booking.Status.CONFIRMED,
                Booking.Status.COMPLETED,
                Booking.Status.DISPUTING,
            ]
        )
        | Q(
            lesson_type=Booking.LessonType.TRIAL,
            settlement_reason__in=TRIAL_CONSUMING_SETTLEMENT_REASONS,
        )
    ).exists()
    if has_blocking_booking:
        return False

    timely_trial_cancels = student_bookings.filter(
        lesson_type=Booking.LessonType.TRIAL,
        settlement_reason=Booking.SettlementReason.STUDENT_CANCELLED,
    ).count()
    if timely_trial_cancels > TRIAL_TIMELY_RESCHEDULE_LIMIT:
        return False

    tenant = Tenant.objects.filter(teacher_profile=teacher).first()
    email_hash = get_student_trial_email_hash(student)
    if tenant is not None and email_hash:
        claim = TrialClaim.objects.filter(
            tenant=tenant,
            canonical_email_hash=email_hash,
        ).first()
        if claim is not None and claim.status == TrialClaim.Status.ACTIVE_HOLD:
            expire_stale_bookings(teacher=teacher, trial_claim=claim)
            claim.refresh_from_db()
            if claim.status == TrialClaim.Status.ACTIVE_HOLD:
                now_ts = timezone.now()
                stale_unlinked_ids = [
                    candidate.id
                    for candidate in Booking.objects.filter(
                        teacher=teacher,
                        lesson_type=Booking.LessonType.TRIAL,
                        status=Booking.Status.PENDING,
                        start_at__lte=now_ts,
                        trial_claim__isnull=True,
                    ).select_related("student")
                    if get_student_trial_email_hash(candidate.student) == email_hash
                ]
                if stale_unlinked_ids:
                    expire_stale_bookings(
                        teacher=teacher,
                        now=now_ts,
                        booking_ids=stale_unlinked_ids,
                    )
                    claim.refresh_from_db()

        if claim is not None:
            if claim.status in (
                TrialClaim.Status.ACTIVE_HOLD,
                TrialClaim.Status.CONSUMED,
            ):
                return False
            if claim.timely_cancel_count > TRIAL_TIMELY_RESCHEDULE_LIMIT:
                return False

    return True


def _build_lesson_option_item(
    *,
    key: str,
    title: str,
    duration_minutes: int,
    price: Decimal | None,
    price_display: str,
    is_selected: bool,
    lesson_type: str | None = None,
    subtitle: str = "",
) -> dict:
    item = {
        "key": key,
        "title": title,
        "duration_minutes": duration_minutes,
        "duration_display": f"{duration_minutes} min",
        "price": price,
        "price_display": price_display,
        "is_selected": is_selected,
    }
    if lesson_type is not None:
        item["lesson_type"] = lesson_type
        item["lesson_type_display"] = dict(Booking.LessonType.choices)[lesson_type]
    if subtitle:
        item["subtitle"] = subtitle
    return item


def _format_regular_price(price: Decimal | None) -> str:
    return f"${price:.2f}" if price is not None else "$0.00"


def _format_trial_price(price: Decimal | None) -> str:
    return f"${price:.2f}" if price else "Free"


def get_eligible_lesson_options(teacher, student):
    """
    Returns the list of selectable lesson options for a student based on eligibility.
    First-time eligible students receive Trial (25m), Regular (25m), and Regular (50m)
    with Trial pre-selected.
    Returning students (or when trial is not offered) receive Regular (25m) and Regular (50m)
    with Regular (50m) pre-selected.
    """
    trial_eligible = is_trial_eligible(teacher, student)
    options = []

    if trial_eligible:
        options.append(
            _build_lesson_option_item(
                key="trial",
                title="Trial Lesson",
                duration_minutes=25,
                price=teacher.trial_price,
                price_display=_format_trial_price(teacher.trial_price),
                is_selected=True,
                lesson_type=Booking.LessonType.TRIAL,
                subtitle="Introductory session",
            )
        )

    options.append(
        _build_lesson_option_item(
            key="regular_25",
            title="Regular Lesson (25m)",
            duration_minutes=25,
            price=teacher.lesson_price_25 if teacher else None,
            price_display=_format_regular_price(
                teacher.lesson_price_25 if teacher else None
            ),
            is_selected=False,
            lesson_type=Booking.LessonType.REGULAR,
            subtitle="Quick focused session",
        )
    )

    options.append(
        _build_lesson_option_item(
            key="regular_50",
            title="Regular Lesson (50m)",
            duration_minutes=50,
            price=teacher.lesson_price if teacher else None,
            price_display=_format_regular_price(
                teacher.lesson_price if teacher else None
            ),
            is_selected=not trial_eligible,
            lesson_type=Booking.LessonType.REGULAR,
            subtitle="Standard comprehensive session",
        )
    )

    return options


def get_public_preview_lesson_options(teacher):
    """
    Return public Availability Preview lesson options ('trial' if offered, 'regular_25',
    'regular_50') without requiring an authenticated student account.
    """
    options = []
    offers_trial = bool(teacher and teacher.offers_trial)

    if offers_trial:
        trial_is_free = teacher.trial_price is None or teacher.trial_price == Decimal(
            "0.00"
        )
        options.append(
            _build_lesson_option_item(
                key="trial",
                title=(
                    "Free Trial (25 min)" if trial_is_free else "Trial Lesson (25 min)"
                ),
                duration_minutes=25,
                price=teacher.trial_price,
                price_display=_format_trial_price(teacher.trial_price),
                is_selected=True,
            )
        )

    options.append(
        _build_lesson_option_item(
            key="regular_25",
            title="25 min",
            duration_minutes=25,
            price=teacher.lesson_price_25 if teacher else None,
            price_display=_format_regular_price(
                teacher.lesson_price_25 if teacher else None
            ),
            is_selected=False,
        )
    )

    options.append(
        _build_lesson_option_item(
            key="regular_50",
            title="50 min",
            duration_minutes=50,
            price=teacher.lesson_price if teacher else None,
            price_display=_format_regular_price(
                teacher.lesson_price if teacher else None
            ),
            is_selected=not offers_trial,
        )
    )

    return options


def parse_week_start_param(raw_value: str | None, today: date) -> date:
    """Parse an ISO week_start query param, clamping safely to >= today."""
    cleaned = (raw_value or "").strip()
    if cleaned:
        try:
            parsed = date.fromisoformat(cleaned)
            return max(parsed, today)
        except ValueError:
            pass
    return today


def compute_containing_week_start(target_date: date, today: date) -> date:
    """Return the `today + 7*k` week_start date containing `target_date` (>= today)."""
    if target_date <= today:
        return today
    week_offset = (target_date - today).days // 7
    return today + timedelta(days=7 * week_offset)


def build_week_navigation_payload(
    *,
    html: str,
    week_start: date,
    week_days: list[date],
    today: date,
    viewer_timezone: str,
    duration_minutes: int,
    extra: dict | None = None,
) -> dict:
    """Build the shared JSON payload for week-navigation AJAX endpoints."""
    prev_week_start = week_start - timedelta(days=7)
    payload = {
        "html": html,
        "week_start": week_start.isoformat(),
        "week_label": f"{week_start.strftime('%b %d')} – {week_days[-1].strftime('%b %d, %Y')}",
        "prev_week_start": prev_week_start.isoformat(),
        "next_week_start": (week_start + timedelta(days=7)).isoformat(),
        "can_go_prev": prev_week_start >= today,
        "is_future_week": week_start > today,
        "today_week_start": today.isoformat(),
        "viewer_timezone": viewer_timezone,
        "duration_minutes": duration_minutes,
    }
    if extra:
        payload.update(extra)
    return payload


def build_duration_package_badge(duration_packages: list[dict]) -> str:
    """Summarize active packages for one duration into a single lesson-option badge."""
    if not duration_packages:
        return ""
    if len(duration_packages) == 1:
        return duration_packages[0]["badge_label"]
    total_credits = sum(pkg["available_credits"] for pkg in duration_packages)
    credits_word = "credit" if total_credits == 1 else "credits"
    return f"{total_credits} {credits_word} left · {len(duration_packages)} packs"


def get_student_booking_payment_sources(
    teacher,
    student,
    viewer_tz: ZoneInfo,
    *,
    now: datetime | None = None,
) -> dict:
    """
    Build active package credit sources (in FEFO order) and wallet coverage info
    for student_booking.html without mutating balances.
    """
    from wallet.services import get_student_wallet_snapshot

    current_time = now or timezone.now()
    horizon_days = int(getattr(settings, "PACKAGE_BOOKING_HORIZON_DAYS", 7))
    tenant = (
        Tenant.objects.filter(teacher_profile=teacher).first()
        if teacher is not None
        else None
    )
    snapshot = get_student_wallet_snapshot(student)
    packages_by_duration: dict[str, list[dict]] = {"25": [], "50": []}

    if teacher is not None and tenant is not None and tenant.payments_enabled:
        active_pkgs = list(
            StudentPackage.objects.filter(
                tenant=tenant,
                student=student,
                teacher=teacher,
                status=StudentPackage.Status.ACTIVE,
                used_credits__lt=F("total_credits") - F("reserved_credits"),
            ).order_by(
                F("expires_at").asc(nulls_last=True),
                "purchased_at",
                "id",
            )
        )
        for pkg in active_pkgs:
            effective_deadline = pkg.effective_expires_at
            if effective_deadline is not None and current_time >= effective_deadline:
                continue

            dur_key = str(pkg.duration_minutes)
            if dur_key not in packages_by_duration:
                continue

            in_grace = bool(
                pkg.expires_at is not None
                and pkg.grace_expires_at is not None
                and current_time >= pkg.expires_at
            )
            if pkg.expires_at is None:
                deadline_label = "No expiration"
                horizon_dt = None
                horizon_label = ""
            elif in_grace:
                local_grace = timezone.localtime(pkg.grace_expires_at, viewer_tz)
                deadline_label = f"Grace until {local_grace.strftime('%b %d')}"
                horizon_dt = pkg.grace_expires_at
                horizon_label = (
                    f"Book lessons on or before {local_grace.strftime('%b %d, %Y')}"
                )
            else:
                local_exp = timezone.localtime(pkg.expires_at, viewer_tz)
                deadline_label = f"Expires {local_exp.strftime('%b %d')}"
                horizon_dt = pkg.expires_at + timedelta(days=horizon_days)
                local_horizon = timezone.localtime(horizon_dt, viewer_tz)
                horizon_label = (
                    f"Book lessons up to {local_horizon.strftime('%b %d, %Y')}"
                )

            avail_credits = pkg.available_credits
            credits_word = "credit" if avail_credits == 1 else "credits"
            packages_by_duration[dur_key].append(
                {
                    "id": pkg.id,
                    "title": pkg.title,
                    "duration_minutes": pkg.duration_minutes,
                    "available_credits": avail_credits,
                    "total_credits": pkg.total_credits,
                    "deadline_label": deadline_label,
                    "horizon_iso": horizon_dt.isoformat() if horizon_dt else "",
                    "horizon_label": horizon_label,
                    "option_label": (
                        f"{pkg.title} ({avail_credits} {credits_word} left · {deadline_label})"
                    ),
                    "badge_label": f"{avail_credits} {credits_word} left · {deadline_label}",
                }
            )

    price_25 = (
        teacher.lesson_price_25
        if teacher and teacher.lesson_price_25 is not None
        else Decimal("0.00")
    )
    price_50 = (
        teacher.lesson_price
        if teacher and teacher.lesson_price is not None
        else Decimal("0.00")
    )
    price_trial = (
        teacher.trial_price
        if teacher and teacher.offers_trial and teacher.trial_price is not None
        else Decimal("0.00")
    )
    payments_enabled = bool(tenant is not None and tenant.payments_enabled)
    badges_by_duration = {
        dur: build_duration_package_badge(pkgs)
        for dur, pkgs in packages_by_duration.items()
    }
    return {
        "packages_by_duration": packages_by_duration,
        "badges_by_duration": badges_by_duration,
        "payments_enabled": payments_enabled,
        "wallet_available_balance": f"{snapshot.available_balance:.2f}",
        "price_trial": f"{price_trial:.2f}",
        "price_25": f"{price_25:.2f}",
        "price_50": f"{price_50:.2f}",
        "wallet_covers_trial": snapshot.available_balance >= price_trial,
        "wallet_covers_25": snapshot.available_balance >= price_25,
        "wallet_covers_50": snapshot.available_balance >= price_50,
    }


def resolve_lesson_option(teacher, student, lesson_option: str):
    """
    Validates and resolves a lesson_option key ('trial', 'regular_25', 'regular_50')
    against teacher rates and student eligibility.
    Returns (lesson_type, price, duration_minutes).
    Raises ValidationError on invalid option or ineligibility.
    """
    if not lesson_option:
        raise ValidationError("lesson_option is required.")

    if lesson_option == "trial":
        if not teacher or not teacher.offers_trial:
            raise ValidationError("Trial lessons are not offered by this teacher.")
        if not is_trial_eligible(teacher, student):
            raise ValidationError("You are not eligible for a trial lesson.")
        return Booking.LessonType.TRIAL, teacher.trial_price, 25

    elif lesson_option == "regular_25":
        if not teacher or teacher.lesson_price_25 is None:
            raise ValidationError("25-minute lesson pricing is not configured.")
        return Booking.LessonType.REGULAR, teacher.lesson_price_25, 25

    elif lesson_option == "regular_50":
        if not teacher or teacher.lesson_price is None:
            raise ValidationError("50-minute lesson pricing is not configured.")
        return Booking.LessonType.REGULAR, teacher.lesson_price, 50

    else:
        raise ValidationError(f"Invalid lesson option: '{lesson_option}'.")


def get_lesson_type_and_price(teacher, student):
    """
    Returns (lesson_type, price, duration_minutes) for a given student.
    First-time students receive trial settings if offered by teacher.
    Pending, confirmed, and completed bookings count towards previous lessons
    to prevent duplicate trial requests while one is pending.
    """
    if is_trial_eligible(teacher, student):
        return (
            Booking.LessonType.TRIAL,
            teacher.trial_price,
            teacher.trial_duration_minutes,
        )
    return (
        Booking.LessonType.REGULAR,
        teacher.lesson_price,
        teacher.lesson_duration_minutes,
    )


def get_calendar_grid(year: int, month: int, *, teacher=None, student=None):
    """
    Generate a monthly calendar grid (Sun-Sat) with pre-fetched bookings.
    Captures the entire visible grid span (including visible edge days from adjacent months).
    """
    expire_stale_bookings(teacher=teacher, student=student)

    if teacher is not None:
        viewer_tz = ZoneInfo(teacher.user.timezone)
    elif student is not None:
        viewer_tz = ZoneInfo(student.timezone)
    else:
        raise ValueError("Must provide either teacher or student.")

    cal = calendar.Calendar(firstweekday=6)
    month_matrix = cal.monthdatescalendar(year, month)

    # Capture boundaries of the full visible grid (including adjacent month days)
    grid_start_date = month_matrix[0][0]
    grid_end_date = month_matrix[-1][-1]

    range_start = datetime.combine(grid_start_date, time.min, tzinfo=viewer_tz)
    range_end = datetime.combine(grid_end_date, time.max, tzinfo=viewer_tz)

    booking_filter = {
        "start_at__lt": range_end,
        "end_at__gt": range_start,
    }

    if teacher is not None:
        bookings = (
            Booking.objects.filter(teacher=teacher, **booking_filter)
            .select_related("student")
            .order_by("start_at")
        )
    else:
        bookings = (
            Booking.objects.filter(student=student, **booking_filter)
            .select_related("teacher__user")
            .order_by("start_at")
        )

    bookings_by_date = defaultdict(list)
    for booking in bookings:
        local_date = timezone.localtime(booking.start_at, viewer_tz).date()
        bookings_by_date[local_date].append(booking)

    today = timezone.localtime(timezone.now(), viewer_tz).date()

    calendar_grid = []
    for week in month_matrix:
        week_data = []
        for day_date in week:
            week_data.append(
                {
                    "date": day_date,
                    "day": day_date.day,
                    "is_current_month": day_date.month == month,
                    "is_today": day_date == today,
                    "bookings": bookings_by_date.get(day_date, []),
                }
            )
        calendar_grid.append(week_data)

    return calendar_grid


def get_calendar_navigation(request, today: date):
    """Parses year and month from GET query parameters and provides next/prev links."""
    try:
        current_year = int(request.GET.get("year", today.year))
        current_month = int(request.GET.get("month", today.month))
        if not (1 <= current_month <= 12):
            raise ValueError
    except (ValueError, TypeError):
        current_year = today.year
        current_month = today.month

    if current_month == 1:
        prev_month = 12
        prev_year = current_year - 1
    else:
        prev_month = current_month - 1
        prev_year = current_year

    if current_month == 12:
        next_month = 1
        next_year = current_year + 1
    else:
        next_month = current_month + 1
        next_year = current_year

    return {
        "current_year": current_year,
        "current_month": current_month,
        "month_label": date(current_year, current_month, 1).strftime("%B %Y"),
        "prev_year": prev_year,
        "prev_month": prev_month,
        "next_year": next_year,
        "next_month": next_month,
        "today_year": today.year,
        "today_month": today.month,
        "today_iso": today.isoformat(),
        "is_current_month_view": current_year == today.year
        and current_month == today.month,
    }


def should_show_teacher_name_on_calendar() -> bool:
    """Return whether student calendar cells should repeat the teacher name.

    Defaults to False in single-teacher tenant deployments; future multi-teacher
    support can flip this per student/tenant context.
    """
    return False


def get_week_data(teacher, student_tz, week_days, duration_minutes: int):
    """
    For each day in week_days (dates in the student's local calendar),
    returns available slots as dicts with an aware `start_at` and
    student-local display times.

    Optimized: Uses a local memoization cache so teacher days aren't computed
    redundantly across day boundaries.
    """
    slots_cache = {}

    def fetch_slots_for_teacher_day(t_day):
        if t_day not in slots_cache:
            slots_cache[t_day] = get_available_start_times(
                teacher, t_day, duration_minutes
            )
        return slots_cache[t_day]

    duration_delta = timedelta(minutes=duration_minutes)
    week_data = []

    for day in week_days:
        candidate_slots = []
        for teacher_day in (day - timedelta(days=1), day, day + timedelta(days=1)):
            candidate_slots.extend(fetch_slots_for_teacher_day(teacher_day))

        day_slots = []
        for slot_start in sorted(set(candidate_slots)):
            local_start = timezone.localtime(slot_start, student_tz)
            if local_start.date() != day:
                continue
            local_end = timezone.localtime(slot_start + duration_delta, student_tz)
            day_slots.append(
                {
                    "start_at": slot_start,
                    "local_start_time": local_start.time(),
                    "local_end_time": local_end.time(),
                }
            )

        week_data.append({"day": day, "slots": day_slots})

    return week_data


def _parse_student_package_selection(
    student_package_id: int | str | None,
) -> tuple[bool, int | None]:
    """
    Parse explicit student_package_id selection:
    - None / "" -> (False, None): auto-select FEFO package, fall back to wallet.
    - "wallet" -> (True, None): explicitly use cash Wallet.available_balance.
    - numeric ID -> (False, int): explicitly require that StudentPackage.
    """
    if student_package_id is None:
        return False, None
    if isinstance(student_package_id, str):
        cleaned = student_package_id.strip()
        if not cleaned:
            return False, None
        if cleaned.lower() == "wallet":
            return True, None
        try:
            pkg_id = int(cleaned)
        except ValueError as exc:
            raise ValidationError("Invalid student_package_id.") from exc
    elif isinstance(student_package_id, int) and not isinstance(
        student_package_id, bool
    ):
        pkg_id = student_package_id
    else:
        raise ValidationError("Invalid student_package_id.")

    if pkg_id <= 0:
        raise ValidationError("Invalid student_package_id.")
    return False, pkg_id


def _validate_package_for_slot(
    pkg: StudentPackage,
    *,
    duration_minutes: int,
    start_at: datetime,
    now: datetime,
) -> None:
    """Validate status, duration, credits, effective expiry, and horizon cap for a package."""
    if pkg.duration_minutes != duration_minutes:
        raise ValidationError(
            f"Selected package is for {pkg.duration_minutes}-minute lessons, "
            f"not {duration_minutes}-minute lessons."
        )
    if pkg.status == StudentPackage.Status.EXPIRED:
        raise PackageExpiredError("This lesson package has expired.")
    if pkg.status == StudentPackage.Status.EXHAUSTED:
        raise InsufficientPackageCreditsError(
            "This lesson package has no remaining credits."
        )
    if pkg.status != StudentPackage.Status.ACTIVE:
        raise ValidationError("This lesson package is not active.")
    if pkg.available_credits <= 0:
        raise InsufficientPackageCreditsError(
            "This lesson package has no remaining credits."
        )

    if pkg.expires_at is None:
        return

    effective_expiry = pkg.effective_expires_at
    if effective_expiry is not None and now >= effective_expiry:
        raise PackageExpiredError("This lesson package has expired.")

    in_grace = pkg.grace_expires_at is not None and now >= pkg.expires_at
    if in_grace:
        if start_at > pkg.grace_expires_at:
            raise PackageBookingHorizonError(
                "Lessons booked during a post-expiry grace period must start "
                "on or before the grace expiration date."
            )
    else:
        horizon_days = int(getattr(settings, "PACKAGE_BOOKING_HORIZON_DAYS", 7))
        max_start_at = pkg.expires_at + timedelta(days=horizon_days)
        if start_at > max_start_at:
            raise PackageBookingHorizonError(
                f"Lessons using this package cannot be scheduled more than "
                f"{horizon_days} days past package expiration."
            )


def _is_package_eligible_for_fefo(
    pkg: StudentPackage,
    *,
    duration_minutes: int,
    start_at: datetime,
    now: datetime,
) -> bool:
    try:
        _validate_package_for_slot(
            pkg,
            duration_minutes=duration_minutes,
            start_at=start_at,
            now=now,
        )
        return True
    except (ValidationError, PackageError):
        return False


def _allocate_package_credit_amount(pkg: StudentPackage) -> Decimal:
    """
    Self-healing penny allocation: when placing a hold on the last open credit
    (used_credits + reserved_credits == total_credits - 1), allocate the exact
    residual so out-of-order cancellations/completions sum to exact total_paid.
    """
    if pkg.used_credits + pkg.reserved_credits == pkg.total_credits - 1:
        return (pkg.remaining_value - pkg.reserved_amount).quantize(Decimal("0.01"))
    return (pkg.total_paid / Decimal(pkg.total_credits)).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN
    )


def create_booking_with_hold(
    *,
    teacher,
    student,
    start_at: datetime,
    lesson_option: str,
    resolve_fn=None,
    student_package_id: int | str | None = None,
    now: datetime | None = None,
    visitor_id: uuid.UUID | None = None,
) -> Booking:
    """
    Atomically locks TeacherProfile, validates slot availability, creates a Booking,
    and enforces prepaid package or wallet holds when tenant payments are enabled
    under TeacherProfile -> Booking -> Wallet -> StudentPackage lock order.
    """
    resolver = resolve_fn or resolve_lesson_option
    force_wallet, requested_pkg_id = _parse_student_package_selection(
        student_package_id
    )
    current_time = now or timezone.now()

    if requested_pkg_id is not None and lesson_option not in (
        "regular_25",
        "regular_50",
    ):
        raise ValidationError("Lesson packages can only be used for regular lessons.")

    with transaction.atomic():
        locked_teacher = (
            TeacherProfile.objects.select_for_update()
            .select_related("user")
            .get(pk=teacher.pk)
        )

        lesson_type, price, duration_minutes = resolver(
            locked_teacher, student, lesson_option
        )

        teacher_tz = ZoneInfo(locked_teacher.user.timezone)
        teacher_local_date = timezone.localtime(start_at, teacher_tz).date()
        available_starts = get_available_start_times(
            locked_teacher, teacher_local_date, duration_minutes
        )

        if start_at not in available_starts:
            raise SlotUnavailableError("This time is no longer available.")

        tenant = Tenant.objects.filter(teacher_profile=locked_teacher).first()
        is_zero_price = price is None or price == Decimal("0.00")
        end_at = start_at + timedelta(minutes=duration_minutes)
        requires_hold = (
            not is_zero_price and tenant is not None and tenant.payments_enabled
        )

        if requested_pkg_id is not None and not requires_hold:
            raise ValidationError(
                "Lesson packages cannot be applied to free or non-prepaid bookings."
            )

        initial_payment_status = (
            Booking.PaymentStatus.NOT_REQUIRED
            if is_zero_price
            else (
                Booking.PaymentStatus.RESERVED
                if requires_hold
                else Booking.PaymentStatus.UNPAID
            )
        )
        initial_held_amount = price if requires_hold else Decimal("0.00")
        trial_claim = (
            _acquire_trial_claim_hold(tenant=tenant, student=student)
            if lesson_type == Booking.LessonType.TRIAL
            else None
        )

        booking = Booking.objects.create(
            student=student,
            teacher=locked_teacher,
            trial_claim=trial_claim,
            start_at=start_at,
            end_at=end_at,
            lesson_type=lesson_type,
            price=price,
            duration_minutes=duration_minutes,
            payment_status=initial_payment_status,
            held_amount=initial_held_amount,
        )

        if requires_hold:
            wallet = Wallet.objects.filter(
                tenant=tenant, user=student, currency=tenant.default_currency
            ).first()
            if wallet is None:
                mismatched_wallet = Wallet.objects.filter(
                    tenant=tenant, user=student
                ).first()
                if mismatched_wallet is not None:
                    raise CurrencyMismatchError(
                        f"Wallet currency {mismatched_wallet.currency} does not match "
                        f"tenant default currency {tenant.default_currency}."
                    )
                wallet = get_or_create_wallet(
                    user=student, tenant=tenant, currency=tenant.default_currency
                )

            locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)
            if locked_wallet.currency != tenant.default_currency:
                raise CurrencyMismatchError(
                    f"Wallet currency {locked_wallet.currency} does not match "
                    f"tenant default currency {tenant.default_currency}."
                )
            if locked_wallet.is_frozen:
                raise WalletFrozenError(
                    f"Wallet {locked_wallet.pk} is frozen; cannot reserve funds."
                )

            selected_pkg = None
            if lesson_option in ("regular_25", "regular_50") and not force_wallet:
                if requested_pkg_id is not None:
                    selected_pkg = (
                        StudentPackage.objects.select_for_update()
                        .filter(
                            pk=requested_pkg_id,
                            tenant=tenant,
                            student=student,
                            teacher=locked_teacher,
                        )
                        .first()
                    )
                    if selected_pkg is None:
                        raise StudentPackageNotFoundError("Lesson package not found.")
                    _validate_package_for_slot(
                        selected_pkg,
                        duration_minutes=duration_minutes,
                        start_at=start_at,
                        now=current_time,
                    )
                else:
                    candidates = list(
                        StudentPackage.objects.select_for_update()
                        .filter(
                            tenant=tenant,
                            student=student,
                            teacher=locked_teacher,
                            duration_minutes=duration_minutes,
                            status=StudentPackage.Status.ACTIVE,
                            used_credits__lt=F("total_credits") - F("reserved_credits"),
                        )
                        .order_by(
                            F("expires_at").asc(nulls_last=True),
                            "purchased_at",
                            "id",
                        )
                    )
                    for candidate in candidates:
                        if _is_package_eligible_for_fefo(
                            candidate,
                            duration_minutes=duration_minutes,
                            start_at=start_at,
                            now=current_time,
                        ):
                            selected_pkg = candidate
                            break

            if selected_pkg is not None:
                held_amount = _allocate_package_credit_amount(selected_pkg)
                selected_pkg.reserved_credits += 1
                selected_pkg.reserved_amount = (
                    selected_pkg.reserved_amount + held_amount
                ).quantize(Decimal("0.01"))
                selected_pkg.save(
                    update_fields=["reserved_credits", "reserved_amount", "updated_at"]
                )

                booking.student_package = selected_pkg
                booking.held_amount = held_amount
                booking.save(
                    update_fields=["student_package", "held_amount", "updated_at"]
                )
            else:
                try:
                    reserve_funds(
                        tenant=tenant,
                        wallet=locked_wallet,
                        amount=price,
                        idempotency_key=f"tenant:{tenant.id}:booking:{booking.id}:reserve",
                        reference_id=f"booking_{booking.id}",
                        description=f"Booking hold: booking #{booking.id}",
                    )
                except InsufficientBalanceError as exc:
                    raise InsufficientBalanceError(
                        "Insufficient balance for booking hold"
                    ) from exc

        safe_record_backend_funnel_event(
            tenant=tenant,
            event_name=FunnelEvent.EventName.BOOKING_REQUESTED,
            visitor_id=visitor_id,
            user=student,
            prefer_signup_visitor=True,
            metadata={
                "lesson_type": booking.lesson_type,
                "duration_minutes": booking.duration_minutes,
            },
        )
        return booking


def can_open_dispute(booking: Booking, *, now=None) -> bool:
    """Return True when a booking is eligible for student dispute initiation."""
    if now is None:
        now = timezone.now()
    window_hours = getattr(settings, "DISPUTE_WINDOW_HOURS", 48)
    return (
        booking.status == Booking.Status.CONFIRMED
        and not booking.cancellation_requested
        and booking.end_at <= now <= booking.end_at + timedelta(hours=window_hours)
    )


def open_dispute(*, booking: Booking, student, reason: str = "", now=None) -> Booking:
    """
    Student-only dispute initiation under TeacherProfile -> Booking row locks.
    Transitions CONFIRMED booking within [end_at, end_at + DISPUTE_WINDOW_HOURS] to DISPUTING
    while leaving held funds RESERVED.
    """
    if now is None:
        now = timezone.now()

    window_hours = getattr(settings, "DISPUTE_WINDOW_HOURS", 48)
    clean_reason = (reason or "").strip()

    with transaction.atomic():
        TeacherProfile.objects.select_for_update().get(pk=booking.teacher_id)
        locked_booking = Booking.objects.select_for_update().get(pk=booking.pk)

        if student is None or locked_booking.student_id != getattr(student, "id", None):
            raise ValidationError("Only the enrolled student can dispute this lesson.")

        if locked_booking.status == Booking.Status.COMPLETED:
            raise ValidationError("Lesson completion is final.")

        if locked_booking.status != Booking.Status.CONFIRMED:
            raise ValidationError("Only confirmed lessons can be disputed.")

        if locked_booking.cancellation_requested:
            raise ValidationError(
                "Cannot dispute a lesson with a pending cancellation request."
            )

        if now < locked_booking.end_at:
            raise ValidationError("Cannot dispute an unfinished lesson.")

        if now > locked_booking.end_at + timedelta(hours=window_hours):
            raise ValidationError("Dispute window has expired.")

        locked_booking.status = Booking.Status.DISPUTING
        locked_booking.dispute_opened_at = now
        locked_booking.dispute_reason = clean_reason
        locked_booking.save(
            update_fields=[
                "status",
                "dispute_opened_at",
                "dispute_reason",
                "updated_at",
            ]
        )
        notify_dispute_opened(locked_booking)
        booking_id = locked_booking.id
        transaction.on_commit(
            lambda bid=booking_id: _dispatch_dispute_opened_email(bid)
        )
        return locked_booking


class _DisputeResolutionOutcome(NamedTuple):
    action: str
    settlement_reason: str
    target_status: str


_DISPUTE_RESOLUTION_MAP = {
    Booking.DisputeResolution.STUDENT_FAVOR: _DisputeResolutionOutcome(
        action="release",
        settlement_reason=Booking.SettlementReason.DISPUTE_STUDENT_FAVOR,
        target_status=Booking.Status.RESOLVED,
    ),
    Booking.DisputeResolution.TEACHER_FAVOR: _DisputeResolutionOutcome(
        action="consume",
        settlement_reason=Booking.SettlementReason.DISPUTE_TEACHER_FAVOR,
        target_status=Booking.Status.COMPLETED,
    ),
}


def _dispatch_dispute_opened_email(booking_id: int) -> None:
    from . import tasks as booking_tasks

    booking_tasks.safe_send_dispute_opened_email(booking_id)


def _dispatch_dispute_resolved_email(booking_id: int, resolution: str) -> None:
    from . import tasks as booking_tasks

    booking_tasks.safe_send_dispute_resolved_emails(booking_id, resolution)


def resolve_dispute(
    *,
    tenant: Tenant,
    booking: Booking,
    teacher_user,
    resolution: str,
) -> Booking:
    """
    Resolve an active DISPUTING booking under TeacherProfile -> Booking -> Wallet locks.
    Executes settle_booking for STUDENT_FAVOR (release -> RESOLVED) or TEACHER_FAVOR
    (consume -> COMPLETED), records dispute_resolved_by/dispute_resolution, and dispatches
    email + in-app notifications to both parties on commit.
    """
    if resolution not in _DISPUTE_RESOLUTION_MAP:
        raise ValidationError("Resolution must be 'STUDENT_FAVOR' or 'TEACHER_FAVOR'.")

    outcome = _DISPUTE_RESOLUTION_MAP[resolution]

    with transaction.atomic():
        locked_teacher = TeacherProfile.objects.select_for_update().get(
            pk=booking.teacher_id
        )
        if tenant.teacher_profile_id != locked_teacher.pk:
            raise TenantMismatchError(
                f"Booking {booking.pk} does not belong to tenant {tenant.pk}."
            )
        if teacher_user is None or locked_teacher.user_id != getattr(
            teacher_user, "id", None
        ):
            raise ValidationError(
                "Only the booking's teacher can resolve this dispute."
            )

        locked_booking = Booking.objects.select_for_update().get(pk=booking.pk)
        if locked_booking.status != Booking.Status.DISPUTING:
            raise DisputeConflictError(
                f"Cannot resolve dispute: booking status is '{locked_booking.status}', expected 'disputing'."
            )

        finalize_booking_settlement(
            booking=locked_booking,
            action=outcome.action,
            reason=outcome.settlement_reason,
            actor=teacher_user,
            tenant=tenant,
        )

        locked_booking.status = outcome.target_status
        locked_booking.dispute_resolved_by = teacher_user
        locked_booking.dispute_resolution = resolution
        locked_booking.save(
            update_fields=[
                "status",
                "dispute_resolved_by",
                "dispute_resolution",
                "updated_at",
            ]
        )

        if outcome.target_status == Booking.Status.COMPLETED:
            safe_record_trial_completed(booking=locked_booking, tenant=tenant)

        notify_dispute_resolved(locked_booking, resolution=resolution)
        booking_id = locked_booking.id
        transaction.on_commit(
            lambda bid=booking_id, res=resolution: _dispatch_dispute_resolved_email(
                bid, res
            )
        )

        booking.status = locked_booking.status
        booking.payment_status = locked_booking.payment_status
        booking.settlement_reason = locked_booking.settlement_reason
        booking.dispute_resolved_by = locked_booking.dispute_resolved_by
        booking.dispute_resolution = locked_booking.dispute_resolution
        booking.updated_at = locked_booking.updated_at
        return locked_booking
