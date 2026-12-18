import json
import logging
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.avatar_utils import get_avatar_color
from accounts.decorators import (
    student_required,
    teacher_required,
    terms_accepted_required,
)
from accounts.legal import (
    get_terms_gate_state,
    load_terms_markdown,
    render_terms_html,
)
from accounts.models import StudentProfile, Tenant
from accounts.rate_limiting import (
    check_trial_booking_rate_limit,
    get_client_ip,
    record_trial_booking_attempt,
)
from chat.services import record_booking_event
from packages.exceptions import PackageError
from packages.models import StudentPackage
from portfolio.analytics import (
    get_visitor_id_from_request,
    safe_record_trial_completed,
)
from portfolio.models import TeacherProfile
from wallet.exceptions import (
    CurrencyMismatchError,
    InsufficientBalanceError,
    WalletFrozenError,
)

from .forms import ReviewForm
from .models import Booking, RegularAvailability, Review, WeeklyOverride
from .notifications import (
    mark_booking_reminders_read,
    mark_booking_requests_read,
    notify_booking_cancelled,
    notify_booking_confirmed,
    notify_booking_declined,
    notify_booking_requested,
    notify_cancellation_requested,
)
from .services import (
    SlotUnavailableError,
    build_week_navigation_payload,
    can_open_dispute,
    compute_containing_week_start,
    create_booking_with_hold,
    expire_stale_bookings,
    finalize_booking_settlement,
    get_availability_windows,
    get_calendar_grid,
    get_calendar_navigation,
    get_eligible_lesson_options,
    get_student_booking_payment_sources,
    get_week_data,
    is_timely_cancellation,
)
from .services import open_dispute as open_dispute_service
from .services import (
    parse_week_start_param,
    resolve_lesson_option,
    should_show_teacher_name_on_calendar,
)
from .tasks import (
    safe_send_booking_cancelled_email,
    safe_send_booking_confirmed_email,
    safe_send_booking_declined_email,
    safe_send_cancellation_requested_email,
    send_booking_request_notifications,
)

logger = logging.getLogger(__name__)

DASHBOARD_PAGE_SIZE = 6


def safe_record_booking_event(booking, event_type: str):
    """Safely record booking chat timeline event without raising to caller."""
    try:
        return record_booking_event(booking, event_type)
    except Exception:
        logger.exception(
            "Failed to record booking event '%s' for booking #%s",
            event_type,
            getattr(booking, "id", None),
        )
        return None


def _settle_booking_for_teacher(
    *,
    teacher: TeacherProfile,
    booking: Booking,
    action: str,
    actor,
    reason: str,
    record_non_reserved_reason: bool = True,
) -> None:
    """Resolve the teacher's tenant and settle booking holds and TrialClaim inside the active atomic block."""
    tenant = Tenant.objects.filter(teacher_profile=teacher).first()
    finalize_booking_settlement(
        booking=booking,
        action=action,
        reason=reason,
        actor=actor,
        tenant=tenant,
        record_non_reserved_reason=record_non_reserved_reason,
    )


def _get_student_pending_queryset(student):
    return (
        Booking.objects.filter(
            student=student,
            status=Booking.Status.PENDING,
        )
        .select_related("teacher", "teacher__user", "student_package")
        .order_by("start_at")
    )


def _get_student_upcoming_queryset(student, now):
    grace_cutoff = now - timedelta(minutes=Booking.JOIN_WINDOW_POST_END_MINUTES)
    return (
        Booking.objects.filter(
            student=student,
            status=Booking.Status.CONFIRMED,
            end_at__gte=grace_cutoff,
        )
        .select_related("teacher", "teacher__user", "student_package")
        .order_by("start_at")
    )


def _get_student_past_queryset(student, now):
    grace_cutoff = now - timedelta(minutes=Booking.JOIN_WINDOW_POST_END_MINUTES)
    return (
        Booking.objects.filter(student=student)
        .filter(
            Q(
                status__in=[
                    Booking.Status.COMPLETED,
                    Booking.Status.DISPUTING,
                    Booking.Status.RESOLVED,
                ]
            )
            | Q(status=Booking.Status.CONFIRMED, end_at__lt=grace_cutoff)
        )
        .select_related("teacher", "teacher__user", "review", "student_package")
        .order_by("-start_at")
    )


def _get_teacher_upcoming_queryset(teacher_user):
    return (
        Booking.objects.filter(
            teacher__user=teacher_user,
            status=Booking.Status.CONFIRMED,
        )
        .select_related("student", "teacher", "student_package")
        .order_by("start_at")
    )


def _get_teacher_past_queryset(teacher_user):
    return (
        Booking.objects.filter(
            teacher__user=teacher_user,
            status=Booking.Status.COMPLETED,
        )
        .select_related("student", "review", "student_package")
        .order_by("-start_at")
    )


@student_required
def student_dashboard(request):
    expire_stale_bookings(student=request.user)

    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
    now = timezone.now()

    if is_ajax:
        section = request.GET.get("section")
        page_number = request.GET.get("page", 1)

        if section == "upcoming":
            upcoming_qs = _get_student_upcoming_queryset(request.user, now)
            paginator = Paginator(upcoming_qs, DASHBOARD_PAGE_SIZE)
            page_obj = paginator.get_page(page_number)
            response = render(
                request,
                "partials/_lesson_card_items.html",
                {
                    "upcoming_bookings": page_obj,
                },
            )
            response["X-Has-Next"] = "true" if page_obj.has_next() else "false"
            response["X-Next-Page"] = (
                str(page_obj.next_page_number()) if page_obj.has_next() else ""
            )
            return response

        elif section == "past":
            past_qs = _get_student_past_queryset(request.user, now)
            paginator = Paginator(past_qs, DASHBOARD_PAGE_SIZE)
            page_obj = paginator.get_page(page_number)
            response = render(
                request,
                "partials/_past_lesson_card_items.html",
                {
                    "past_bookings": page_obj,
                },
            )
            response["X-Has-Next"] = "true" if page_obj.has_next() else "false"
            response["X-Next-Page"] = (
                str(page_obj.next_page_number()) if page_obj.has_next() else ""
            )
            return response

        return HttpResponseBadRequest("Invalid or missing section parameter.")

    pending_qs = _get_student_pending_queryset(request.user)

    upcoming_qs = _get_student_upcoming_queryset(request.user, now)
    upcoming_paginator = Paginator(upcoming_qs, DASHBOARD_PAGE_SIZE)
    upcoming_page = upcoming_paginator.get_page(1)

    past_qs = _get_student_past_queryset(request.user, now)
    past_paginator = Paginator(past_qs, DASHBOARD_PAGE_SIZE)
    past_page = past_paginator.get_page(1)

    has_upcoming_lessons = upcoming_qs.exists()
    has_pending_requests = pending_qs.exists()
    has_past_lessons = past_qs.exists()
    show_getting_started = (
        not has_upcoming_lessons and not has_pending_requests and not has_past_lessons
    )

    return render(
        request,
        "booking/student_dashboard.html",
        {
            "pending_bookings": pending_qs,
            "upcoming_bookings": upcoming_page,
            "upcoming_has_next": upcoming_page.has_next(),
            "past_bookings": past_page,
            "past_has_next": past_page.has_next(),
            "has_past_lessons": has_past_lessons,
            "show_getting_started": show_getting_started,
            "viewer_timezone": request.user.timezone,
        },
    )


_ISO_SPACE_OFFSET_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?) (\d{2}:\d{2})$"
)


def _parse_aware_start_at(raw_value: str | None) -> datetime | None:
    """Parse an ISO-8601 aware start_at query parameter safely."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    space_match = _ISO_SPACE_OFFSET_RE.match(cleaned)
    if space_match:
        cleaned = f"{space_match.group(1)}+{space_match.group(2)}"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


@student_required
def student_booking(request):
    student_tz = ZoneInfo(request.user.timezone)
    today = timezone.localtime(timezone.now(), student_tz).date()
    teacher = TeacherProfile.objects.select_related("user").first()

    lesson_options = get_eligible_lesson_options(teacher, request.user)
    requested_option = (request.GET.get("lesson_option") or "").strip()
    trial_ineligible_fallback = False
    if requested_option == "trial" and not any(
        opt["key"] == "trial" for opt in lesson_options
    ):
        trial_ineligible_fallback = bool(teacher and teacher.offers_trial)
        requested_option = "regular_25"

    if requested_option and any(
        opt["key"] == requested_option for opt in lesson_options
    ):
        for opt in lesson_options:
            opt["is_selected"] = opt["key"] == requested_option

    target_start_at = _parse_aware_start_at(request.GET.get("start_at"))
    week_start_param = (
        request.GET.get("week_start") or request.GET.get("week") or ""
    ).strip()
    week_start = parse_week_start_param(week_start_param, today)

    if target_start_at is not None:
        target_local_date = timezone.localtime(target_start_at, student_tz).date()
        outside_explicit_week = bool(week_start_param) and not (
            week_start <= target_local_date < week_start + timedelta(days=7)
        )
        if not week_start_param or outside_explicit_week:
            week_start = compute_containing_week_start(target_local_date, today)

    week_days = [week_start + timedelta(days=i) for i in range(7)]

    booking_sources = get_student_booking_payment_sources(
        teacher, request.user, student_tz
    )
    pkgs_by_dur = booking_sources["packages_by_duration"]
    badges_by_dur = booking_sources["badges_by_duration"]
    for opt in lesson_options:
        if opt["key"] in ("regular_25", "regular_50"):
            opt["package_badge"] = badges_by_dur.get(str(opt["duration_minutes"]), "")
        else:
            opt["package_badge"] = ""

    raw_preselected_pkg = (request.GET.get("student_package_id") or "").strip()
    preselected_package_id = (
        int(raw_preselected_pkg) if raw_preselected_pkg.isdigit() else None
    )
    booking_sources["preselected_package_id"] = preselected_package_id

    selected_option = next((opt for opt in lesson_options if opt["is_selected"]), None)
    duration_minutes = selected_option["duration_minutes"] if selected_option else 50
    initial_matching_packages = (
        pkgs_by_dur.get(str(duration_minutes), [])
        if selected_option and selected_option["key"] in ("regular_25", "regular_50")
        else []
    )
    initial_wallet_covers = (
        booking_sources["wallet_covers_25"]
        if duration_minutes == 25
        else booking_sources["wallet_covers_50"]
    )
    show_initial_source_selector = len(initial_matching_packages) > 1 or (
        len(initial_matching_packages) == 1 and initial_wallet_covers
    )
    has_any_multi_source = (
        len(pkgs_by_dur.get("25", [])) > 1
        or (len(pkgs_by_dur.get("25", [])) == 1 and booking_sources["wallet_covers_25"])
        or len(pkgs_by_dur.get("50", [])) > 1
        or (len(pkgs_by_dur.get("50", [])) == 1 and booking_sources["wallet_covers_50"])
    )
    has_any_package = bool(pkgs_by_dur.get("25") or pkgs_by_dur.get("50"))
    initial_selected_pkg = next(
        (p for p in initial_matching_packages if p["id"] == preselected_package_id),
        initial_matching_packages[0] if initial_matching_packages else None,
    )
    initial_selected_source = (
        str(initial_selected_pkg["id"]) if initial_selected_pkg is not None else ""
    )
    initial_selected_horizon_label = (
        initial_selected_pkg["horizon_label"]
        if initial_selected_pkg is not None
        else ""
    )
    show_initial_single_package_summary = (
        len(initial_matching_packages) == 1 and not initial_wallet_covers
    )
    week_data = get_week_data(teacher, student_tz, week_days, duration_minutes)

    preselected_start_at = ""
    preselected_slot_available = False
    preselected_slot_unavailable = False
    preselected_slot_label = ""
    if target_start_at is not None:
        matched_slot = next(
            (
                slot
                for day_info in week_data
                for slot in day_info["slots"]
                if slot["start_at"] == target_start_at
            ),
            None,
        )
        if matched_slot is not None:
            preselected_slot_available = True
            preselected_start_at = matched_slot["start_at"].isoformat()
            local_slot_dt = timezone.localtime(matched_slot["start_at"], student_tz)
            preselected_slot_label = local_slot_dt.strftime("%a, %b %d at %H:%M")
        else:
            preselected_slot_unavailable = True

    has_preserved_slot = target_start_at is not None
    next_params = {
        "lesson_option": (selected_option["key"] if selected_option else "regular_50"),
        "week_start": week_start.isoformat(),
    }
    if target_start_at is not None:
        next_params["start_at"] = preselected_start_at or target_start_at.isoformat()
    current_booking_next_url = (
        f"{reverse('booking:student_booking')}?{urlencode(next_params)}"
    )

    prev_week_start = week_start - timedelta(days=7)
    can_go_prev = prev_week_start >= today

    teacher_profile_picture = (
        teacher.profile_picture.url if (teacher and teacher.profile_picture) else None
    )
    terms_required, terms_accepted = get_terms_gate_state(
        request.user,
        teacher=teacher,
        only_if_payments_enabled=True,
    )

    context = {
        "week_data": week_data,
        "week_start": week_start,
        "next_week_start": week_start + timedelta(days=7),
        "prev_week_start": prev_week_start,
        "can_go_prev": can_go_prev,
        "is_future_week": week_start > today,
        "today": today,
        "teacher": teacher,
        "lesson_options": lesson_options,
        "selected_option": selected_option,
        "duration_minutes": duration_minutes,
        "booking_sources_data": booking_sources,
        "initial_matching_packages": initial_matching_packages,
        "initial_wallet_covers": initial_wallet_covers,
        "show_initial_source_selector": show_initial_source_selector,
        "has_any_multi_source": has_any_multi_source,
        "has_any_package": has_any_package,
        "show_initial_single_package_summary": show_initial_single_package_summary,
        "initial_single_package": (
            initial_selected_pkg if show_initial_single_package_summary else None
        ),
        "initial_selected_source": initial_selected_source,
        "initial_selected_horizon_label": initial_selected_horizon_label,
        "teacher_avatar_color": (
            get_avatar_color(teacher.user.id) if teacher else "#4F7A62"
        ),
        "teacher_profile_picture": teacher_profile_picture,
        "viewer_timezone": request.user.timezone,
        "terms_required": terms_required,
        "terms_accepted": terms_accepted,
        "terms_version": settings.TERMS_CURRENT_VERSION,
        "terms_html": render_terms_html(load_terms_markdown()),
        "is_email_verified": bool(request.user.is_email_verified),
        "has_preserved_slot": has_preserved_slot,
        "preselected_start_at": preselected_start_at,
        "preselected_slot_available": preselected_slot_available,
        "preselected_slot_unavailable": preselected_slot_unavailable,
        "preselected_slot_label": preselected_slot_label,
        "trial_ineligible_fallback": trial_ineligible_fallback,
        "current_booking_next_url": current_booking_next_url,
    }
    return render(request, "booking/student_booking.html", context)


@student_required
def student_booking_week_ajax(request):
    student_tz = ZoneInfo(request.user.timezone)
    today = timezone.localtime(timezone.now(), student_tz).date()

    week_start = parse_week_start_param(request.GET.get("week_start"), today)

    week_days = [week_start + timedelta(days=i) for i in range(7)]
    teacher = TeacherProfile.objects.select_related("user").first()

    duration_param = request.GET.get("duration")
    lesson_option_param = request.GET.get("lesson_option")

    duration_minutes = None
    if duration_param:
        try:
            val = int(duration_param)
            if val in (25, 50):
                duration_minutes = val
        except (ValueError, TypeError):
            pass

    if duration_minutes is None and lesson_option_param:
        try:
            _, _, duration_minutes = resolve_lesson_option(
                teacher, request.user, lesson_option_param
            )
        except ValidationError:
            pass

    if duration_minutes is None:
        lesson_options = get_eligible_lesson_options(teacher, request.user)
        selected_option = next(
            (opt for opt in lesson_options if opt["is_selected"]), None
        )
        duration_minutes = (
            selected_option["duration_minutes"] if selected_option else 50
        )

    week_data = get_week_data(teacher, student_tz, week_days, duration_minutes)

    html = render_to_string(
        "partials/_day_picker_columns.html", {"week_data": week_data}, request=request
    )

    return JsonResponse(
        build_week_navigation_payload(
            html=html,
            week_start=week_start,
            week_days=week_days,
            today=today,
            viewer_timezone=request.user.timezone,
            duration_minutes=duration_minutes,
        )
    )


@student_required
@require_POST
@terms_accepted_required(only_if_payments_enabled=True)
def book_slot(request):
    if not request.user.is_email_verified:
        return JsonResponse({"error": "email_unverified"}, status=403)

    start_at_str = request.POST.get("start_at")
    if not start_at_str:
        return JsonResponse({"error": "start_at is required."}, status=400)

    lesson_option = request.POST.get("lesson_option")
    if not lesson_option:
        return JsonResponse({"error": "lesson_option is required."}, status=400)

    if lesson_option == "trial":
        client_ip = get_client_ip(request)
        is_allowed, retry_after = check_trial_booking_rate_limit(client_ip)
        if not is_allowed:
            minutes = max(1, round(retry_after / 60))
            response = JsonResponse(
                {
                    "error": (
                        f"Too many trial booking requests from this IP address. "
                        f"Please try again in {minutes} minute{'s' if minutes != 1 else ''}."
                    ),
                    "retry_after": retry_after,
                },
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            return response
        record_trial_booking_attempt(client_ip)

    student_package_id = request.POST.get("student_package_id")

    try:
        start_at_val = datetime.fromisoformat(start_at_str)
        if timezone.is_naive(start_at_val):
            return JsonResponse({"error": "Invalid start_at format."}, status=400)
    except ValueError:
        return JsonResponse({"error": "Invalid start_at format."}, status=400)

    teacher = TeacherProfile.objects.select_related("user").first()
    if not teacher:
        return JsonResponse({"error": "No active teacher found."}, status=404)

    if teacher.user == request.user:
        return JsonResponse(
            {"error": "You cannot book your own availability."}, status=400
        )

    try:
        with transaction.atomic():
            booking = create_booking_with_hold(
                teacher=teacher,
                student=request.user,
                start_at=start_at_val,
                lesson_option=lesson_option,
                resolve_fn=resolve_lesson_option,
                student_package_id=student_package_id,
                visitor_id=get_visitor_id_from_request(request),
            )

            booking_id = booking.id
            notify_booking_requested(booking)
            transaction.on_commit(
                lambda: send_booking_request_notifications(booking_id)
            )
            transaction.on_commit(
                lambda: safe_record_booking_event(booking, "booking_requested")
            )

    except SlotUnavailableError as e:
        return JsonResponse({"error": str(e)}, status=409)
    except InsufficientBalanceError as e:
        return JsonResponse(
            {
                "error": str(e),
                "code": "insufficient_balance",
                "topup_url": f"{reverse('wallet:student_wallet')}?topup=1",
            },
            status=402,
        )
    except WalletFrozenError as e:
        return JsonResponse({"error": str(e)}, status=403)
    except CurrencyMismatchError as e:
        return JsonResponse({"error": str(e)}, status=400)
    except PackageError as e:
        return JsonResponse({"error": str(e)}, status=e.status_code)
    except IntegrityError:
        return JsonResponse({"error": "This time is no longer available."}, status=409)
    except ValidationError as e:
        error_msg = e.message if hasattr(e, "message") else str(e)
        return JsonResponse({"error": error_msg}, status=400)
    except Exception:
        logger.exception("Unexpected error in book_slot")
        return JsonResponse(
            {
                "error": "An unexpected error occurred. Please refresh the page to check your booking."
            },
            status=500,
        )

    confirmation_message = "Booking request sent — awaiting tutor confirmation."
    messages.success(
        request,
        confirmation_message,
        extra_tags="booking_requested",
        fail_silently=True,
    )

    return JsonResponse(
        {
            "success": True,
            "booking_id": booking.id,
            "lesson_type": booking.get_lesson_type_display(),
            "price": str(booking.price) if booking.price is not None else "Free",
            "duration_minutes": booking.duration_minutes,
            "message": confirmation_message,
            "pending_requests_url": f"{reverse('booking:student_dashboard')}#pendingRequestsStrip",
        }
    )


@teacher_required
def teacher_dashboard(request):
    teacher = request.user.teacher_profile
    expire_stale_bookings(teacher=teacher)

    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"

    if is_ajax:
        section = request.GET.get("section")
        page_number = request.GET.get("page", 1)

        if section == "upcoming":
            upcoming_qs = _get_teacher_upcoming_queryset(request.user)
            paginator = Paginator(upcoming_qs, DASHBOARD_PAGE_SIZE)
            page_obj = paginator.get_page(page_number)
            response = render(
                request,
                "partials/_lesson_card_items.html",
                {
                    "upcoming_bookings": page_obj,
                },
            )
            response["X-Has-Next"] = "true" if page_obj.has_next() else "false"
            response["X-Next-Page"] = (
                str(page_obj.next_page_number()) if page_obj.has_next() else ""
            )
            return response

        elif section == "past":
            past_qs = _get_teacher_past_queryset(request.user)
            paginator = Paginator(past_qs, DASHBOARD_PAGE_SIZE)
            page_obj = paginator.get_page(page_number)
            response = render(
                request,
                "partials/_past_lesson_card_items.html",
                {
                    "past_bookings": page_obj,
                },
            )
            response["X-Has-Next"] = "true" if page_obj.has_next() else "false"
            response["X-Next-Page"] = (
                str(page_obj.next_page_number()) if page_obj.has_next() else ""
            )
            return response

        return HttpResponseBadRequest("Invalid or missing section parameter.")

    upcoming_qs = _get_teacher_upcoming_queryset(request.user)
    upcoming_paginator = Paginator(upcoming_qs, DASHBOARD_PAGE_SIZE)
    upcoming_page = upcoming_paginator.get_page(1)

    past_qs = _get_teacher_past_queryset(request.user)
    past_paginator = Paginator(past_qs, DASHBOARD_PAGE_SIZE)
    past_page = past_paginator.get_page(1)

    lesson_requests_count = Booking.objects.filter(
        Q(status=Booking.Status.PENDING) | Q(cancellation_requested=True),
        teacher__user=request.user,
    ).count()

    pending_reviews_count = Review.objects.filter(
        booking__teacher__user=request.user,
        is_approved=False,
    ).count()

    return render(
        request,
        "booking/teacher_dashboard.html",
        {
            "teacher": teacher,
            "upcoming_bookings": upcoming_page,
            "upcoming_has_next": upcoming_page.has_next(),
            "past_bookings": past_page,
            "past_has_next": past_page.has_next(),
            "lesson_requests_count": lesson_requests_count,
            "pending_reviews_count": pending_reviews_count,
        },
    )


@teacher_required
def teacher_lesson_requests(request):
    expire_stale_bookings(teacher=request.user.teacher_profile)
    viewer_tz = ZoneInfo(request.user.timezone)

    lesson_requests = (
        Booking.objects.filter(
            Q(status=Booking.Status.PENDING) | Q(cancellation_requested=True),
            teacher__user=request.user,
        )
        .select_related("student")
        .order_by("start_at")
    )

    for booking in lesson_requests:
        local_start = timezone.localtime(booking.start_at, viewer_tz)
        local_end = timezone.localtime(booking.end_at, viewer_tz)
        booking.local_date = local_start.date()
        booking.time_range = f"{local_start:%H:%M}–{local_end:%H:%M}"
        booking.is_cancellation = booking.cancellation_requested

    return render(
        request,
        "partials/_lesson_requests_list.html",
        {
            "lesson_requests": lesson_requests,
        },
    )


@teacher_required
@require_POST
def respond_to_booking(request, booking_id):
    action = request.POST.get("action")
    marked_notification_ids = []
    unread_notifications_count = 0

    with transaction.atomic():
        teacher = get_object_or_404(
            TeacherProfile.objects.select_for_update(),
            user=request.user,
        )
        booking = get_object_or_404(
            Booking.objects.select_for_update(),
            id=booking_id,
            teacher=teacher,
        )

        if action not in ("accept", "decline"):
            return JsonResponse({"error": "Invalid action."}, status=400)

        if booking.cancellation_requested:
            pass
        elif booking.status == Booking.Status.EXPIRED:
            return JsonResponse(
                {"error": "This lesson request has expired."}, status=400
            )
        elif booking.status == Booking.Status.PENDING:
            if booking.start_at <= timezone.now():
                expire_stale_bookings(teacher=teacher)
                return JsonResponse(
                    {"error": "This lesson request has expired."}, status=400
                )
        else:
            return JsonResponse(
                {"error": "This booking is not awaiting a response."}, status=400
            )

        if booking.cancellation_requested:
            was_confirmed = booking.status == Booking.Status.CONFIRMED
            if action == "accept":
                booking.status = Booking.Status.CANCELLED
            booking.cancellation_requested = False
            booking.save()
            if action == "accept":
                settle_action = "consume" if was_confirmed else "release"
                settle_reason = (
                    Booking.SettlementReason.LATE_CANCEL
                    if (
                        was_confirmed
                        or (
                            booking.lesson_type == Booking.LessonType.TRIAL
                            and not is_timely_cancellation(booking)
                        )
                    )
                    else Booking.SettlementReason.STUDENT_CANCELLED
                )
                _settle_booking_for_teacher(
                    teacher=teacher,
                    booking=booking,
                    action=settle_action,
                    actor=request.user,
                    reason=settle_reason,
                )
                transaction.on_commit(
                    lambda: safe_record_booking_event(booking, "booking_cancelled")
                )
                if was_confirmed:
                    booking_id = booking.id
                    notify_booking_cancelled(booking, cancelled_by=request.user)
                    transaction.on_commit(
                        lambda: safe_send_booking_cancelled_email(booking_id)
                    )
        elif booking.status == Booking.Status.PENDING:
            booking.status = (
                Booking.Status.CONFIRMED
                if action == "accept"
                else Booking.Status.CANCELLED
            )
            booking.save()
            booking_id = booking.id
            if action == "accept":
                notify_booking_confirmed(booking)
                transaction.on_commit(
                    lambda: safe_send_booking_confirmed_email(booking_id)
                )
                transaction.on_commit(
                    lambda: safe_record_booking_event(booking, "booking_confirmed")
                )
            elif action == "decline":
                _settle_booking_for_teacher(
                    teacher=teacher,
                    booking=booking,
                    action="release",
                    actor=request.user,
                    reason=Booking.SettlementReason.TEACHER_DECLINED,
                )
                notify_booking_declined(booking)
                transaction.on_commit(
                    lambda: safe_send_booking_declined_email(booking_id)
                )
                transaction.on_commit(
                    lambda: safe_record_booking_event(booking, "booking_cancelled")
                )

        marked_notification_ids, unread_notifications_count = (
            mark_booking_requests_read(booking)
        )

    return JsonResponse(
        {
            "success": True,
            "unread_notifications_count": unread_notifications_count,
            "marked_notification_ids": marked_notification_ids,
        }
    )


@teacher_required
def student_management(request):
    User = get_user_model()
    students = list(
        User.objects.filter(
            Q(
                bookings__teacher__user=request.user,
                bookings__status__in=[
                    Booking.Status.CONFIRMED,
                    Booking.Status.COMPLETED,
                ],
            )
            | Q(student_packages__teacher__user=request.user)
        ).distinct()
    )

    now = timezone.now()

    # Bulk query all relevant bookings for this teacher and these students in 1 query
    all_bookings = list(
        Booking.objects.filter(
            teacher__user=request.user,
            student__in=students,
            status__in=[Booking.Status.CONFIRMED, Booking.Status.COMPLETED],
        ).order_by("start_at")
    )

    all_packages = list(
        StudentPackage.objects.filter(
            teacher__user=request.user,
            student__in=students,
        ).order_by("-purchased_at", "-id")
    )

    bookings_by_student = {student.id: [] for student in students}
    for b in all_bookings:
        bookings_by_student[b.student_id].append(b)

    packages_by_student = {student.id: [] for student in students}
    for p in all_packages:
        packages_by_student[p.student_id].append(p)

    for student in students:
        s_bookings = bookings_by_student.get(student.id, [])

        past_bookings = [
            b
            for b in s_bookings
            if b.status == Booking.Status.COMPLETED
            or (b.status == Booking.Status.CONFIRMED and b.start_at < now)
        ]
        upcoming_bookings = [
            b
            for b in s_bookings
            if b.status == Booking.Status.CONFIRMED and b.start_at >= now
        ]

        s_packages = packages_by_student.get(student.id, [])
        active_pkgs = [
            p
            for p in s_packages
            if p.status == StudentPackage.Status.ACTIVE and p.available_credits > 0
        ]
        active_credits = sum(p.available_credits for p in active_pkgs)
        total_credits = sum(p.total_credits for p in active_pkgs)

        student.completed_count = len(past_bookings)
        student.upcoming_count = len(upcoming_bookings)
        student.previous_booking = past_bookings[-1] if past_bookings else None
        student.next_booking = upcoming_bookings[0] if upcoming_bookings else None
        student.display_name = student.get_full_name() or student.username
        student.active_package_count = len(active_pkgs)
        student.active_package_credits = active_credits
        student.total_package_credits = total_credits
        student.total_packages_owned = len(s_packages)
        student.has_active_engagement = bool(
            student.upcoming_count > 0 or student.active_package_count > 0
        )

    students.sort(
        key=lambda s: (
            1 if s.previous_booking is None else 0,
            -(s.previous_booking.start_at.timestamp()) if s.previous_booking else 0.0,
            s.display_name.lower(),
            s.id,
        )
    )

    return render(
        request,
        "booking/teacher_student_management.html",
        {
            "students": students,
        },
    )


@teacher_required
def teacher_regular_schedule(request):
    availabilities = RegularAvailability.objects.filter(
        teacher=request.user.teacher_profile,
    ).order_by("day_of_week", "start_time")

    schedule = {str(day): [] for day in range(7)}
    for availability in availabilities:
        schedule[str(availability.day_of_week)].append(
            {
                "id": availability.id,
                "start": availability.start_time.strftime("%H:%M"),
                "end": availability.end_time.strftime("%H:%M"),
            }
        )

    return JsonResponse(schedule)


@teacher_required
@require_POST
def teacher_regular_schedule_add(request):
    if not request.user.is_email_verified:
        return JsonResponse(
            {
                "error": "You must verify your email address before setting availability."
            },
            status=403,
        )

    teacher_profile = request.user.teacher_profile
    replace_id_raw = (request.POST.get("replace_id") or "").strip()
    replace_id = None
    if replace_id_raw:
        if not replace_id_raw.isdigit():
            return JsonResponse({"error": "Invalid availability id."}, status=400)
        replace_id = int(replace_id_raw)
        if not RegularAvailability.objects.filter(
            id=replace_id, teacher=teacher_profile
        ).exists():
            return JsonResponse({"error": "Availability slot not found."}, status=404)

    availability = RegularAvailability(
        teacher=teacher_profile,
        day_of_week=request.POST.get("day_of_week"),
        start_time=request.POST.get("start_time"),
        end_time=request.POST.get("end_time"),
    )

    try:
        with transaction.atomic():
            if replace_id is not None:
                RegularAvailability.objects.filter(
                    id=replace_id, teacher=teacher_profile
                ).delete()
            availability.full_clean()
            availability.save()
    except ValidationError as e:
        return JsonResponse({"error": e.message_dict}, status=400)

    return JsonResponse(
        {
            "id": availability.id,
            "day_of_week": availability.day_of_week,
            "start": availability.start_time.strftime("%H:%M"),
            "end": availability.end_time.strftime("%H:%M"),
        }
    )


@teacher_required
@require_POST
def teacher_regular_schedule_delete(request, availability_id):
    availability = get_object_or_404(
        RegularAvailability,
        id=availability_id,
        teacher=request.user.teacher_profile,
    )
    availability.delete()
    return JsonResponse({"success": True})


def _serialize_weekly_override(override: WeeklyOverride) -> dict:
    return {
        "id": override.id,
        "date": override.date.isoformat(),
        "date_label": f"{override.date.strftime('%a, %b')} {override.date.day}, {override.date.year}",
        "is_available": override.is_available,
        "start": override.start_time.strftime("%H:%M") if override.start_time else None,
        "end": override.end_time.strftime("%H:%M") if override.end_time else None,
    }


@teacher_required
def teacher_weekly_override(request):
    tz = ZoneInfo(request.user.timezone)
    today = timezone.localtime(timezone.now(), tz).date()
    default_week_start = today - timedelta(days=today.weekday())

    week_start_param = request.GET.get("week_start")
    if week_start_param:
        try:
            week_start = date.fromisoformat(week_start_param)
        except ValueError:
            week_start = default_week_start
    else:
        week_start = default_week_start

    week_days = [week_start + timedelta(days=i) for i in range(7)]
    teacher_profile = request.user.teacher_profile

    regular_availabilities = RegularAvailability.objects.filter(teacher=teacher_profile)
    regular_by_day = {}
    for reg in regular_availabilities:
        regular_by_day.setdefault(reg.day_of_week, []).append(
            {
                "start": reg.start_time.strftime("%H:%M"),
                "end": reg.end_time.strftime("%H:%M"),
            }
        )

    overrides = WeeklyOverride.objects.filter(
        teacher=teacher_profile,
        date__range=(week_start, week_start + timedelta(days=6)),
    ).order_by("date", "start_time", "id")

    days = {}
    for day in week_days:
        days[day.isoformat()] = {
            "is_past": day < today,
            "regular_ranges": regular_by_day.get(day.weekday(), []),
            "override_ranges": [],
            "is_day_off": False,
            "day_off_override_id": None,
        }

    for override in overrides:
        day_bucket = days[override.date.isoformat()]
        if not override.is_available:
            day_bucket["is_day_off"] = True
            day_bucket["day_off_override_id"] = override.id
        else:
            day_bucket["override_ranges"].append(
                {
                    "id": override.id,
                    "start": override.start_time.strftime("%H:%M"),
                    "end": override.end_time.strftime("%H:%M"),
                }
            )

    upcoming_overrides_qs = WeeklyOverride.objects.filter(
        teacher=teacher_profile,
        date__gte=today,
    ).order_by("date", "start_time", "id")
    upcoming_overrides = [_serialize_weekly_override(o) for o in upcoming_overrides_qs]

    week_end = week_days[-1]
    if week_start.month == week_end.month:
        week_label = f"{week_start.strftime('%b')} {week_start.day}\u2013{week_end.day}, {week_end.year}"
    else:
        week_label = f"{week_start.strftime('%b')} {week_start.day} \u2013 {week_end.strftime('%b')} {week_end.day}, {week_end.year}"

    return JsonResponse(
        {
            "today": today.isoformat(),
            "week_start": week_start.isoformat(),
            "week_label": week_label,
            "prev_week_start": (week_start - timedelta(days=7)).isoformat(),
            "next_week_start": (week_start + timedelta(days=7)).isoformat(),
            "days": days,
            "upcoming_overrides": upcoming_overrides,
        }
    )


MAX_OVERRIDE_RANGE_DAYS = 90


def _parse_bool_param(raw_value, *, default: bool) -> bool:
    if raw_value is None or str(raw_value).strip() == "":
        return default
    normalized = str(raw_value).strip().lower()
    if normalized in ("true", "1", "yes", "on"):
        return True
    if normalized in ("false", "0", "no", "off"):
        return False
    raise ValueError("Invalid boolean parameter.")


def _parse_override_date_range(post_data) -> list[date]:
    raw_start = (post_data.get("start_date") or "").strip()
    raw_end = (post_data.get("end_date") or "").strip()
    raw_single = (post_data.get("date") or "").strip()

    if raw_start:
        start_d = date.fromisoformat(raw_start)
        end_d = date.fromisoformat(raw_end) if raw_end else start_d
    elif raw_single:
        start_d = date.fromisoformat(raw_single)
        end_d = start_d
    else:
        raise ValueError("Please select a date or date range.")

    if end_d < start_d:
        raise ValueError("End date must be on or after start date.")

    total_days = (end_d - start_d).days + 1
    if total_days > MAX_OVERRIDE_RANGE_DAYS:
        raise ValueError(f"Date range cannot exceed {MAX_OVERRIDE_RANGE_DAYS} days.")

    return [start_d + timedelta(days=offset) for offset in range(total_days)]


def _parse_override_intervals(post_data, *, is_available: bool) -> list[tuple]:
    raw_intervals = (post_data.get("intervals") or "").strip()
    if raw_intervals:
        try:
            parsed = json.loads(raw_intervals)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid intervals format.") from exc
        if not isinstance(parsed, list) or not parsed:
            raise ValueError("Please provide at least one time interval.")
        if not is_available:
            raise ValueError(
                "Start and end times must be empty when marking a day as full-day off."
            )
        result = []
        for item in parsed:
            if not isinstance(item, dict):
                raise ValueError("Invalid interval entry.")
            s_time = (
                str(item.get("start_time") or item.get("start") or "")
            ).strip() or None
            e_time = (
                str(item.get("end_time") or item.get("end") or "")
            ).strip() or None
            result.append((s_time, e_time))
        return result

    raw_start_time = (post_data.get("start_time") or "").strip() or None
    raw_end_time = (post_data.get("end_time") or "").strip() or None
    return [(raw_start_time, raw_end_time)]


@teacher_required
@require_POST
def teacher_weekly_override_add(request):
    if not request.user.is_email_verified:
        return JsonResponse(
            {
                "error": "You must verify your email address before setting availability."
            },
            status=403,
        )

    try:
        is_available = _parse_bool_param(request.POST.get("is_available"), default=True)
        replace_existing = _parse_bool_param(
            request.POST.get("replace_existing"), default=False
        )
        target_dates = _parse_override_date_range(request.POST)
        intervals = _parse_override_intervals(request.POST, is_available=is_available)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)

    teacher_profile = request.user.teacher_profile

    created_overrides = []
    try:
        with transaction.atomic():
            if replace_existing:
                WeeklyOverride.objects.filter(
                    teacher=teacher_profile,
                    date__in=target_dates,
                ).delete()

            for target_date in target_dates:
                for start_t, end_t in intervals:
                    override = WeeklyOverride(
                        teacher=teacher_profile,
                        date=target_date,
                        start_time=start_t,
                        end_time=end_t,
                        is_available=is_available,
                    )
                    override.full_clean()
                    override.save()
                    created_overrides.append(override)
    except ValidationError as e:
        err_text = " ".join(e.messages).lower()
        payload = {"error": e.message_dict}
        if "already exists" in err_text or "full-day off" in err_text:
            payload["code"] = "override_conflict"
        return JsonResponse(payload, status=400)

    first_payload = _serialize_weekly_override(created_overrides[0])
    return JsonResponse(
        {
            **first_payload,
            "count": len(created_overrides),
            "created": [_serialize_weekly_override(o) for o in created_overrides],
        }
    )


@teacher_required
@require_POST
def teacher_weekly_override_delete(request, override_id):
    override = get_object_or_404(
        WeeklyOverride,
        id=override_id,
        teacher=request.user.teacher_profile,
    )
    override.delete()
    return JsonResponse({"success": True})


@teacher_required
def teacher_calendar(request):
    teacher = get_object_or_404(TeacherProfile, user=request.user)
    tz = ZoneInfo(request.user.timezone)
    now_local = timezone.localtime(timezone.now(), tz)
    today = now_local.date()
    nav = get_calendar_navigation(request, today)

    calendar_grid = get_calendar_grid(
        teacher=teacher,
        year=nav["current_year"],
        month=nav["current_month"],
    )

    User = get_user_model()
    students = (
        StudentProfile.objects.filter(
            user__bookings__teacher=teacher,
            user__role=User.Role.STUDENT,
            user__is_active=True,
            user__is_staff=False,
            user__is_superuser=False,
        )
        .select_related("user")
        .distinct()
        .order_by("user__first_name", "user__last_name", "user__username")
    )

    context = {
        "teacher": teacher,
        "calendar_grid": calendar_grid,
        "students": students,
        "ajax_url_name": "booking:teacher_calendar_ajax",
        "viewer_timezone": request.user.timezone,
        "teacher_now_iso": now_local.replace(tzinfo=None).isoformat(timespec="seconds"),
        **nav,
    }
    return render(request, "booking/teacher_calendar.html", context)


def _parse_local_calendar_bound(raw_value: str | None, tz: ZoneInfo) -> datetime | None:
    """Interpret FullCalendar's UTC wall-clock query bound as a datetime in `tz`."""
    if not raw_value:
        return None
    normalized = raw_value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed.replace(tzinfo=tz)


@teacher_required
def teacher_calendar_events(request):
    teacher = get_object_or_404(TeacherProfile, user=request.user)
    tz = ZoneInfo(request.user.timezone)

    raw_start = request.GET.get("start")
    raw_end = request.GET.get("end")
    try:
        if raw_start and raw_end:
            start_local = _parse_local_calendar_bound(raw_start, tz)
            end_local = _parse_local_calendar_bound(raw_end, tz)
        else:
            today = timezone.localtime(timezone.now(), tz).date()
            monday = today - timedelta(days=today.weekday())
            start_local = datetime.combine(monday, datetime.min.time(), tzinfo=tz)
            end_local = start_local + timedelta(days=7)
    except ValueError:
        return JsonResponse({"error": "Invalid start or end parameter."}, status=400)

    if not start_local or not end_local or end_local <= start_local:
        return JsonResponse({"error": "Invalid date range."}, status=400)

    bookings = (
        Booking.objects.filter(
            teacher=teacher,
            start_at__lt=end_local,
            end_at__gt=start_local,
        )
        .select_related("student")
        .order_by("start_at")
    )

    if "statuses" in request.GET:
        raw_statuses = request.GET.get("statuses", "")
        status_list = [s.strip() for s in raw_statuses.split(",") if s.strip()]
        bookings = (
            bookings.filter(status__in=status_list) if status_list else bookings.none()
        )

    raw_students = request.GET.get("students", "")
    if raw_students.strip():
        student_ids = []
        for token in raw_students.split(","):
            token = token.strip()
            if token.isdigit():
                student_ids.append(int(token))
        if student_ids:
            bookings = bookings.filter(student_id__in=student_ids)
        else:
            bookings = bookings.none()

    events = []
    for b in bookings:
        local_start = timezone.localtime(b.start_at, tz)
        local_end = timezone.localtime(b.end_at, tz)
        student_name = b.student.get_full_name() or b.student.username
        status_label = (
            "In Dispute"
            if b.status == Booking.Status.DISPUTING
            else b.get_status_display()
        )
        events.append(
            {
                "id": f"booking-{b.id}",
                "title": student_name,
                "start": local_start.replace(tzinfo=None).isoformat(timespec="seconds"),
                "end": local_end.replace(tzinfo=None).isoformat(timespec="seconds"),
                "classNames": ["fc-booking-event", f"fc-status-{b.status}"],
                "extendedProps": {
                    "bookingId": b.id,
                    "status": b.status,
                    "statusLabel": status_label,
                    "studentId": b.student_id,
                    "studentName": student_name,
                    "lessonType": b.lesson_type,
                    "lessonTypeLabel": b.get_lesson_type_display(),
                    "durationMinutes": b.duration_minutes,
                    "isLive": b.is_live,
                },
            }
        )

    show_availability = request.GET.get(
        "show_availability", "1"
    ).strip().lower() not in ("0", "false", "no")
    if show_availability:
        last_day = (end_local - timedelta(microseconds=1)).date()
        cursor_day = start_local.date()
        while cursor_day <= last_day:
            for w_start, w_end in get_availability_windows(teacher, cursor_day):
                slot_start = datetime.combine(cursor_day, w_start)
                end_day = (
                    cursor_day + timedelta(days=1) if w_end <= w_start else cursor_day
                )
                slot_end = datetime.combine(end_day, w_end)
                events.append(
                    {
                        "id": f"avail-{cursor_day.isoformat()}-{w_start.strftime('%H%M')}",
                        "start": slot_start.isoformat(timespec="seconds"),
                        "end": slot_end.isoformat(timespec="seconds"),
                        "display": "background",
                        "classNames": ["fc-availability-bg"],
                        "extendedProps": {"kind": "availability"},
                    }
                )
            cursor_day += timedelta(days=1)

    return JsonResponse(events, safe=False)


@teacher_required
def teacher_calendar_ajax(request):
    teacher = get_object_or_404(TeacherProfile, user=request.user)
    today = timezone.localtime(timezone.now(), ZoneInfo(request.user.timezone)).date()
    nav = get_calendar_navigation(request, today)

    calendar_grid = get_calendar_grid(
        teacher=teacher,
        year=nav["current_year"],
        month=nav["current_month"],
    )

    context = {
        "calendar_grid": calendar_grid,
        "ajax_url_name": "booking:teacher_calendar_ajax",
        **nav,
    }
    return render(request, "partials/_calendar_grid.html", context)


def _format_lesson_detail_datetime(booking: Booking, viewer_timezone: str) -> str:
    viewer_tz = ZoneInfo(viewer_timezone)
    local_start = timezone.localtime(booking.start_at, viewer_tz)
    local_end = timezone.localtime(booking.end_at, viewer_tz)
    return (
        f"{local_start.strftime('%a, %b')} {local_start.day}, {local_start.year}"
        f" · {local_start.strftime('%H:%M')}–{local_end.strftime('%H:%M')} ({viewer_timezone})"
    )


@teacher_required
def lesson_detail(request, booking_id):
    teacher = get_object_or_404(TeacherProfile, user=request.user)
    booking = get_object_or_404(
        Booking.objects.select_related("student", "teacher", "student_package"),
        pk=booking_id,
        teacher=teacher,
    )

    context = {
        "booking": booking,
        "cancellable_statuses": [Booking.Status.CONFIRMED],
        "cancel_url": reverse(
            "booking:cancel_lesson", kwargs={"booking_id": booking.id}
        ),
        "viewer_timezone": request.user.timezone,
        "date_time_label": _format_lesson_detail_datetime(
            booking, request.user.timezone
        ),
    }
    return render(request, "partials/_lesson_detail_modal.html", context)


@teacher_required
@require_POST
def cancel_lesson(request, booking_id):
    with transaction.atomic():
        teacher = get_object_or_404(
            TeacherProfile.objects.select_for_update(),
            user=request.user,
        )
        booking = get_object_or_404(
            Booking.objects.select_for_update(),
            pk=booking_id,
            teacher=teacher,
            status__in=[Booking.Status.PENDING, Booking.Status.CONFIRMED],
        )

        if booking.is_awaiting_resolution:
            return JsonResponse(
                {
                    "error": "This lesson has already passed and needs resolution, not cancellation."
                },
                status=400,
            )

        was_confirmed = booking.status == Booking.Status.CONFIRMED
        booking.status = Booking.Status.CANCELLED
        booking.save()
        _settle_booking_for_teacher(
            teacher=teacher,
            booking=booking,
            action="release",
            actor=request.user,
            reason=Booking.SettlementReason.TEACHER_CANCELLED,
        )
        booking_id = booking.id
        transaction.on_commit(
            lambda: safe_record_booking_event(booking, "booking_cancelled")
        )
        if was_confirmed:
            notify_booking_cancelled(booking, cancelled_by=request.user)
            transaction.on_commit(lambda: safe_send_booking_cancelled_email(booking_id))
    return JsonResponse({"success": True})


@teacher_required
@require_POST
def complete_lesson(request, booking_id):
    with transaction.atomic():
        teacher = get_object_or_404(
            TeacherProfile.objects.select_for_update(),
            user=request.user,
        )
        booking = get_object_or_404(
            Booking.objects.select_for_update(),
            pk=booking_id,
            teacher=teacher,
            status=Booking.Status.CONFIRMED,
        )

        if booking.cancellation_requested:
            return JsonResponse(
                {
                    "error": (
                        "Cannot complete lesson while a cancellation request is "
                        "pending. Please resolve the cancellation request first."
                    )
                },
                status=400,
            )

        if not booking.is_awaiting_resolution:
            return JsonResponse({"error": "This lesson hasn't ended yet."}, status=400)

        booking.status = Booking.Status.COMPLETED
        booking.completion_note = request.POST.get("note", "").strip()
        booking.save()
        _settle_booking_for_teacher(
            teacher=teacher,
            booking=booking,
            action="consume",
            actor=request.user,
            reason=Booking.SettlementReason.COMPLETED,
        )
        safe_record_trial_completed(
            booking=booking,
            tenant=Tenant.objects.filter(teacher_profile=teacher).first(),
        )
    return JsonResponse({"success": True})


@teacher_required
@require_POST
def mark_lesson_not_held(request, booking_id):
    fault_party = request.POST.get("fault_party")

    with transaction.atomic():
        teacher = get_object_or_404(
            TeacherProfile.objects.select_for_update(),
            user=request.user,
        )
        booking = get_object_or_404(
            Booking.objects.select_for_update(),
            pk=booking_id,
            teacher=teacher,
            status=Booking.Status.CONFIRMED,
        )

        if not booking.is_awaiting_resolution:
            return JsonResponse({"error": "This lesson hasn't ended yet."}, status=400)

        if booking.payment_status == Booking.PaymentStatus.RESERVED:
            if fault_party not in ("teacher", "student"):
                return JsonResponse(
                    {"error": "fault_party must be 'teacher' or 'student'."},
                    status=400,
                )
        elif fault_party not in (None, "", "teacher", "student"):
            return JsonResponse(
                {"error": "fault_party must be 'teacher' or 'student'."},
                status=400,
            )

        had_cancellation_request = booking.cancellation_requested
        booking.status = Booking.Status.CANCELLED
        booking.cancellation_requested = False
        booking.save()

        if fault_party == "student":
            settle_action = "consume"
            settle_reason = Booking.SettlementReason.STUDENT_ABSENT
        else:
            settle_action = "release"
            settle_reason = Booking.SettlementReason.NOT_HELD_TEACHER_FAULT

        _settle_booking_for_teacher(
            teacher=teacher,
            booking=booking,
            action=settle_action,
            actor=request.user,
            reason=settle_reason,
            record_non_reserved_reason=bool(
                fault_party
                or booking.payment_status == Booking.PaymentStatus.NOT_REQUIRED
                or booking.lesson_type == Booking.LessonType.TRIAL
            ),
        )
        if had_cancellation_request:
            mark_booking_requests_read(booking)
    return JsonResponse({"success": True})


@teacher_required
@require_POST
def update_lesson_note(request, booking_id):
    teacher = get_object_or_404(TeacherProfile, user=request.user)
    booking = get_object_or_404(
        Booking,
        pk=booking_id,
        teacher=teacher,
    )

    if booking.status != Booking.Status.COMPLETED:
        return JsonResponse(
            {"error": "Lesson notes can only be updated on completed bookings."},
            status=400,
        )

    note = request.POST.get("note", "").strip()
    if len(note) > 2000:
        return JsonResponse(
            {"error": "Lesson note cannot exceed 2,000 characters."}, status=400
        )

    booking.completion_note = note
    booking.save(update_fields=["completion_note"])
    return JsonResponse({"success": True, "note": note})


@student_required
def student_calendar(request):
    today = timezone.localtime(timezone.now(), ZoneInfo(request.user.timezone)).date()
    nav = get_calendar_navigation(request, today)

    calendar_grid = get_calendar_grid(
        student=request.user,
        year=nav["current_year"],
        month=nav["current_month"],
    )

    context = {
        "calendar_grid": calendar_grid,
        "ajax_url_name": "booking:student_calendar_ajax",
        "viewer_timezone": request.user.timezone,
        "show_teacher_name": should_show_teacher_name_on_calendar(),
        **nav,
    }
    return render(request, "booking/student_calendar.html", context)


@student_required
def student_calendar_ajax(request):
    today = timezone.localtime(timezone.now(), ZoneInfo(request.user.timezone)).date()
    nav = get_calendar_navigation(request, today)

    calendar_grid = get_calendar_grid(
        student=request.user,
        year=nav["current_year"],
        month=nav["current_month"],
    )

    context = {
        "calendar_grid": calendar_grid,
        "ajax_url_name": "booking:student_calendar_ajax",
        "viewer_timezone": request.user.timezone,
        "show_teacher_name": should_show_teacher_name_on_calendar(),
        **nav,
    }
    return render(request, "partials/_calendar_grid.html", context)


def _get_cancellation_window_hours() -> int:
    return getattr(settings, "CANCELLATION_WINDOW_HOURS", 24)


def _get_cancellation_cutoff(booking: Booking):
    return booking.start_at - timedelta(hours=_get_cancellation_window_hours())


def _can_student_cancel_directly(booking: Booking, now=None) -> bool:
    if booking.status == Booking.Status.PENDING:
        return True
    if booking.status != Booking.Status.CONFIRMED or booking.cancellation_requested:
        return False
    if now is None:
        now = timezone.now()
    return now <= _get_cancellation_cutoff(booking)


@contextmanager
def _locked_student_booking(student, booking_id, **filters):
    booking_meta = get_object_or_404(
        Booking.objects.values("id", "teacher_id"),
        pk=booking_id,
        student=student,
        **filters,
    )
    with transaction.atomic():
        teacher = TeacherProfile.objects.select_for_update().get(
            pk=booking_meta["teacher_id"]
        )
        booking = get_object_or_404(
            Booking.objects.select_for_update(),
            pk=booking_id,
            student=student,
            **filters,
        )
        yield teacher, booking


@student_required
def lesson_detail_student(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related("teacher__user", "teacher", "student_package"),
        pk=booking_id,
        student=request.user,
    )

    now = timezone.now()

    can_cancel_directly = _can_student_cancel_directly(booking, now=now)
    can_request_cancellation = (
        booking.status == Booking.Status.CONFIRMED
        and not booking.cancellation_requested
        and not can_cancel_directly
        and now < booking.start_at
    )
    can_dispute = can_open_dispute(booking, now=now)
    review_form = None
    if booking.status == Booking.Status.COMPLETED and not hasattr(booking, "review"):
        review_form = ReviewForm()

    context = {
        "booking": booking,
        "cancellable_statuses": [booking.status] if can_cancel_directly else [],
        "cancel_url": reverse(
            "booking:cancel_lesson_student", kwargs={"booking_id": booking.id}
        ),
        "can_request_cancellation": can_request_cancellation,
        "can_open_dispute": can_dispute,
        "cancellation_window_hours": _get_cancellation_window_hours(),
        "viewer_timezone": request.user.timezone,
        "date_time_label": _format_lesson_detail_datetime(
            booking, request.user.timezone
        ),
        "review_form": review_form,
    }
    return render(request, "partials/_lesson_detail_modal.html", context)


@student_required
@require_POST
def cancel_lesson_student(request, booking_id):
    window_hours = _get_cancellation_window_hours()
    with _locked_student_booking(request.user, booking_id) as (teacher, booking):
        if booking.status not in (Booking.Status.PENDING, Booking.Status.CONFIRMED):
            return JsonResponse(
                {"error": "This lesson cannot be cancelled."},
                status=400,
            )

        now = timezone.now()
        if booking.status == Booking.Status.PENDING and booking.start_at <= now:
            expire_stale_bookings(teacher=teacher, student=request.user, now=now)
            mark_booking_requests_read(booking)
            return JsonResponse(
                {"error": "This lesson request has expired."},
                status=400,
            )

        if booking.status == Booking.Status.CONFIRMED:
            if booking.is_awaiting_resolution or now >= booking.start_at:
                return JsonResponse(
                    {"error": "This lesson has already started or ended."},
                    status=400,
                )
            if booking.cancellation_requested:
                return JsonResponse(
                    {"error": "A cancellation request is already pending."},
                    status=400,
                )
            if not _can_student_cancel_directly(booking, now=now):
                return JsonResponse(
                    {
                        "error": (
                            f"Direct cancellation is disabled within {window_hours} hours of "
                            "lesson start. Please submit a cancellation request."
                        )
                    },
                    status=400,
                )

        was_pending = booking.status == Booking.Status.PENDING
        settle_reason = (
            Booking.SettlementReason.LATE_CANCEL
            if (
                was_pending
                and booking.lesson_type == Booking.LessonType.TRIAL
                and not is_timely_cancellation(booking, now=now)
            )
            else Booking.SettlementReason.STUDENT_CANCELLED
        )
        booking.status = Booking.Status.CANCELLED
        booking.cancellation_requested = False
        booking.save()
        _settle_booking_for_teacher(
            teacher=teacher,
            booking=booking,
            action="release",
            actor=request.user,
            reason=settle_reason,
        )
        if was_pending:
            mark_booking_requests_read(booking)
        else:
            mark_booking_reminders_read(booking)
        transaction.on_commit(
            lambda: safe_record_booking_event(booking, "booking_cancelled")
        )
    return JsonResponse({"success": True})


@student_required
@require_POST
def request_cancellation(request, booking_id):
    window_hours = _get_cancellation_window_hours()
    with _locked_student_booking(
        request.user,
        booking_id,
        status__in=[Booking.Status.PENDING, Booking.Status.CONFIRMED],
        cancellation_requested=False,
    ) as (_, booking):
        now = timezone.now()
        if booking.status != Booking.Status.CONFIRMED:
            return JsonResponse(
                {"error": "Pending requests can be cancelled directly."},
                status=400,
            )
        if now >= booking.start_at:
            return JsonResponse(
                {"error": "This lesson has already started or ended."},
                status=400,
            )
        if _can_student_cancel_directly(booking, now=now):
            return JsonResponse(
                {
                    "error": (
                        f"Direct cancellation is available more than {window_hours} hours in advance."
                    )
                },
                status=400,
            )

        booking.cancellation_requested = True
        booking.save()
        booking_id = booking.id
        notify_cancellation_requested(booking)
        transaction.on_commit(
            lambda: safe_send_cancellation_requested_email(booking_id)
        )
        transaction.on_commit(
            lambda: safe_record_booking_event(booking, "cancellation_requested")
        )
    return JsonResponse({"success": True})


@student_required
@require_POST
def open_dispute(request, booking_id):
    booking = get_object_or_404(
        Booking,
        pk=booking_id,
        student=request.user,
    )
    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        return JsonResponse(
            {"error": "Please provide a reason for opening this dispute."},
            status=400,
        )
    try:
        open_dispute_service(booking=booking, student=request.user, reason=reason)
    except ValidationError as exc:
        error_message = exc.messages[0] if getattr(exc, "messages", None) else str(exc)
        return JsonResponse({"error": error_message}, status=400)
    return JsonResponse({"success": True})


@student_required
@require_POST
def submit_review(request, booking_id):
    booking = get_object_or_404(
        Booking,
        pk=booking_id,
        student=request.user,
        status=Booking.Status.COMPLETED,
    )

    if hasattr(booking, "review"):
        return JsonResponse({"error": "This lesson already has a review."}, status=400)

    form = ReviewForm(request.POST)
    if not form.is_valid():
        first_error = next(iter(form.errors.values()))[0]
        return JsonResponse({"error": first_error}, status=400)

    review = form.save(commit=False)
    review.student = request.user
    review.booking = booking
    review.save()

    return JsonResponse({"success": True})


@teacher_required
def teacher_pending_reviews(request):
    pending_reviews = (
        Review.objects.filter(
            booking__teacher__user=request.user,
            is_approved=False,
        )
        .select_related("student", "booking")
        .order_by("-created_at")
    )

    return render(
        request,
        "partials/_pending_reviews_list.html",
        {
            "pending_reviews": pending_reviews,
        },
    )


@teacher_required
@require_POST
def approve_review(request, review_id):
    review = get_object_or_404(
        Review,
        pk=review_id,
        booking__teacher__user=request.user,
    )
    review.is_approved = True
    review.save()
    return JsonResponse({"success": True})


@teacher_required
@require_POST
def reject_review(request, review_id):
    review = get_object_or_404(
        Review,
        pk=review_id,
        booking__teacher__user=request.user,
    )
    review.delete()
    return JsonResponse({"success": True})
