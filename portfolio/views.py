import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlparse
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import teacher_required
from accounts.forms import StyledPasswordChangeForm
from accounts.legal import (
    extract_terms_version,
    get_default_tenant,
    load_terms_markdown,
    render_privacy_html,
    render_terms_html,
)
from accounts.rate_limiting import (
    check_guest_inquiry_rate_limit,
    get_client_ip,
    record_guest_inquiry_attempt,
)
from accounts.tasks import safe_send_email_change_emails
from accounts.utils import (
    TIMEZONE_ALIASES,
    get_canonical_timezone_choices,
    normalize_timezone_name,
)
from booking.models import Review
from booking.services import (
    build_week_navigation_payload,
    compute_containing_week_start,
    get_next_available_slots,
    get_public_preview_lesson_options,
    get_week_data,
    is_trial_eligible,
    parse_week_start_param,
)
from chat.services import create_guest_inquiry, verify_guest_inquiry_timing_token
from packages.services import (
    build_payment_fallback_chat_url,
    build_storefront_offer_context,
    get_dust_threshold,
)

from .analytics import (
    BeaconValidationError,
    build_conversion_funnel_summary,
    ensure_visitor_cookie,
    handle_beacon_request,
    is_teacher_request,
    prepare_public_csrf_token,
    resolve_or_mint_visitor_id,
    safe_record_backend_funnel_event,
    set_visitor_cookie,
)
from .contacts import CHANNEL_PLATFORM_PLACEHOLDERS, MAX_CONTACT_CHANNELS
from .context_processors import resolve_brand_title
from .forms import (
    CertificateForm,
    ContactChannelFormSet,
    GuestInquiryForm,
    TeacherAccountSettingsForm,
    TeacherBookingSettingsForm,
    TeacherPortfolioSettingsForm,
)
from .models import Certificate, FunnelEvent, TeacherProfile
from .seo import (
    build_landing_json_ld,
    get_default_seo_description,
    get_default_seo_title,
    get_default_site_name,
)

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}


def _parse_youtube_url_parts(url: str | None) -> tuple[str, list[str], str, str]:
    """Parse normalized (host, path_parts, raw_path, query) for YouTube URLs."""
    if not url or not isinstance(url, str):
        return "", [], "", ""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    path_parts = [part for part in parsed.path.split("/") if part]
    return host, path_parts, parsed.path, parsed.query


def extract_youtube_id(url: str | None) -> str | None:
    """Extract an 11-char YouTube video ID from watch, youtu.be, embed, or shorts URLs."""
    host, path_parts, raw_path, query = _parse_youtube_url_parts(url)
    if not host:
        return None

    candidate = None
    if host in ("youtu.be", "www.youtu.be"):
        candidate = path_parts[0] if path_parts else None
    elif host in _YOUTUBE_HOSTS:
        if raw_path == "/watch" or (path_parts and path_parts[0] == "watch"):
            candidate = parse_qs(query).get("v", [None])[0]
        elif len(path_parts) >= 2 and path_parts[0] in ("embed", "shorts"):
            candidate = path_parts[1]

    if candidate and _YOUTUBE_ID_RE.match(candidate):
        return candidate
    return None


def is_youtube_shorts_url(url: str | None) -> bool:
    """Return True when url points to a YouTube Shorts video on an allowed YouTube host."""
    host, path_parts, _, _ = _parse_youtube_url_parts(url)
    if host not in _YOUTUBE_HOSTS:
        return False
    return (
        len(path_parts) >= 2
        and path_parts[0] == "shorts"
        and bool(_YOUTUBE_ID_RE.match(path_parts[1]))
    )


def resolve_intro_video_aspect(teacher) -> str:
    """Resolve portrait or landscape orientation for the teacher's intro video."""
    if not teacher:
        return TeacherProfile.VideoAspect.LANDSCAPE
    if teacher.intro_video_aspect == TeacherProfile.VideoAspect.PORTRAIT:
        return TeacherProfile.VideoAspect.PORTRAIT
    if teacher.intro_video_aspect == TeacherProfile.VideoAspect.LANDSCAPE:
        return TeacherProfile.VideoAspect.LANDSCAPE
    if is_youtube_shorts_url(teacher.intro_video_url):
        return TeacherProfile.VideoAspect.PORTRAIT
    return TeacherProfile.VideoAspect.LANDSCAPE


def resolve_meeting_platform_label(meeting_link: str | None) -> str:
    """Derive a safe live meeting platform label from the configured meeting_link hostname."""
    if not meeting_link or not isinstance(meeting_link, str):
        return "live video"
    try:
        parsed = urlparse(meeting_link.strip())
    except ValueError:
        return "live video"
    if parsed.scheme not in ("http", "https"):
        return "live video"
    host = (parsed.hostname or "").lower()
    if host == "meet.google.com":
        return "Google Meet"
    if host == "zoom.us" or host.endswith(".zoom.us"):
        return "Zoom"
    return "live video"


def _get_approved_reviews(teacher):
    """Return up to 6 approved, non-empty reviews for the given teacher."""
    if not teacher:
        return Review.objects.none()
    return (
        Review.objects.filter(
            is_approved=True,
            booking__teacher=teacher,
        )
        .exclude(comment__isnull=True)
        .exclude(comment__exact="")
        .select_related("student")[:6]
    )


def _is_trial_free(teacher) -> bool:
    """Return True when the teacher's trial lesson has no price set or costs $0.00."""
    return bool(
        teacher
        and (teacher.trial_price is None or teacher.trial_price == Decimal("0.00"))
    )


def landing_page(request):
    prepare_public_csrf_token(request)
    teacher = (
        TeacherProfile.objects.select_related("user")
        .prefetch_related("certificates")
        .first()
    )
    certificates = teacher.certificates.all() if teacher else []
    hero_subtext = (
        teacher.headline
        if teacher and teacher.headline
        else "Unlock your English potential with personalized, engaging lessons tailored to your goals."
    )
    reviews = _get_approved_reviews(teacher)

    tenant = get_default_tenant(teacher=teacher) if teacher else None
    storefront_ctx = build_storefront_offer_context(
        request,
        teacher=teacher,
        tenant=tenant,
    )
    is_student = storefront_ctx["is_student"]

    show_trial_cta = False
    trial_is_free = True
    if teacher and teacher.offers_trial:
        trial_is_free = _is_trial_free(teacher)
        if is_student:
            show_trial_cta = is_trial_eligible(teacher, request.user)
        else:
            show_trial_cta = True

    intro_youtube_id = extract_youtube_id(teacher.intro_video_url) if teacher else None
    is_portrait_intro_video = (
        resolve_intro_video_aspect(teacher) == TeacherProfile.VideoAspect.PORTRAIT
    )
    meeting_platform_label = resolve_meeting_platform_label(
        teacher.meeting_link if teacher else ""
    )
    brand_title = resolve_brand_title(teacher)
    seo_title = (
        f"{brand_title} — 1-on-1 Online English Tutor"
        if teacher
        else get_default_seo_title()
    )
    seo_description = (
        teacher.headline.strip()
        if teacher and teacher.headline and teacher.headline.strip()
        else get_default_seo_description()
    )
    landing_json_ld = build_landing_json_ld(
        request,
        teacher=teacher,
        certificates=certificates,
        description=seo_description,
        brand_title=brand_title,
    )

    strip_offers_trial = bool(
        teacher and teacher.offers_trial and (not is_student or show_trial_cta)
    )
    strip_option = "trial" if strip_offers_trial else "regular_50"
    strip_duration = 25 if strip_offers_trial else 50
    if strip_offers_trial:
        strip_option_label = (
            "Free Trial · 25 min" if trial_is_free else "Trial Lesson · 25 min"
        )
    else:
        strip_option_label = "50 min Lesson"

    default_strip_tz = (
        normalize_timezone_name(teacher.user.timezone, fallback="UTC")
        if teacher and getattr(teacher, "user", None)
        else "UTC"
    )
    strip_tz_name = (
        normalize_timezone_name(request.user.timezone, fallback=default_strip_tz)
        if request.user.is_authenticated
        else default_strip_tz
    )
    strip_tz = ZoneInfo(strip_tz_name)
    strip_today = timezone.localtime(timezone.now(), strip_tz).date()
    raw_next_slots = get_next_available_slots(
        teacher, strip_tz, strip_duration, limit=8, lookahead_days=14
    )
    next_available_slots = []
    for slot in raw_next_slots:
        slot_week_start = compute_containing_week_start(slot["local_date"], strip_today)
        if is_student:
            cta_url = (
                f"{reverse('booking:student_booking')}?"
                f"{urlencode({'lesson_option': strip_option, 'week_start': slot_week_start.isoformat(), 'start_at': slot['start_at'].isoformat()})}"
            )
        else:
            cta_url = build_visitor_slot_signup_url(
                lesson_option=strip_option,
                week_start=slot_week_start,
                start_at=slot["start_at"],
            )
        next_available_slots.append({**slot, "cta_url": cta_url})

    context = {
        "teacher": teacher,
        "tenant": tenant,
        "certificates": certificates,
        "hero_subtext": hero_subtext,
        "intro_youtube_id": intro_youtube_id,
        "is_portrait_intro_video": is_portrait_intro_video,
        "meeting_platform_label": meeting_platform_label,
        "reviews": reviews,
        "show_trial_cta": show_trial_cta,
        "trial_is_free": trial_is_free,
        "next_available_slots": next_available_slots,
        "strip_option": strip_option,
        "strip_option_label": strip_option_label,
        "strip_timezone": strip_tz_name,
        "timezone_aliases": TIMEZONE_ALIASES,
        "seo_title": seo_title,
        "seo_description": seo_description,
        "landing_json_ld": landing_json_ld,
        **storefront_ctx,
    }
    response = render(request, "portfolio/home.html", context)
    ensure_visitor_cookie(request, response)
    return response


def build_visitor_slot_signup_url(
    *,
    lesson_option: str,
    week_start: date,
    start_at: datetime,
) -> str:
    """Build a Sign Up URL that routes a Visitor through registration into student_booking."""
    booking_next = (
        f"{reverse('booking:student_booking')}?"
        f"{urlencode({'lesson_option': lesson_option, 'week_start': week_start.isoformat(), 'start_at': start_at.isoformat()})}"
    )
    return f"{reverse('accounts:student_signup')}?{urlencode({'next': booking_next})}"


def _resolve_preview_context(request, teacher):
    """Resolve timezone, week window, lesson option, and read-only slots for /book/."""
    default_tz = (
        normalize_timezone_name(teacher.user.timezone, fallback="UTC")
        if teacher and getattr(teacher, "user", None)
        else "UTC"
    )
    raw_tz = (request.GET.get("tz") or "").strip()
    tz_explicit = bool(raw_tz)
    viewer_tz_name = (
        normalize_timezone_name(raw_tz, fallback=default_tz)
        if tz_explicit
        else default_tz
    )
    viewer_tz = ZoneInfo(viewer_tz_name)
    today = timezone.localtime(timezone.now(), viewer_tz).date()

    week_start_param = request.GET.get("week_start") or request.GET.get("week")
    week_start = parse_week_start_param(week_start_param, today)

    week_days = [week_start + timedelta(days=i) for i in range(7)]
    lesson_options = get_public_preview_lesson_options(teacher)
    requested_option = (request.GET.get("lesson_option") or "").strip()
    if requested_option and any(
        opt["key"] == requested_option for opt in lesson_options
    ):
        for opt in lesson_options:
            opt["is_selected"] = opt["key"] == requested_option

    selected_option = next(
        (opt for opt in lesson_options if opt["is_selected"]),
        lesson_options[-1],
    )
    duration_minutes = selected_option["duration_minutes"]
    week_data = get_week_data(teacher, viewer_tz, week_days, duration_minutes)
    for day_info in week_data:
        for slot in day_info["slots"]:
            slot["signup_url"] = build_visitor_slot_signup_url(
                lesson_option=selected_option["key"],
                week_start=week_start,
                start_at=slot["start_at"],
            )

    prev_week_start = week_start - timedelta(days=7)
    can_go_prev = prev_week_start >= today
    is_teacher_preview = bool(
        request.user.is_authenticated and request.user.role == request.user.Role.TEACHER
    )

    return {
        "teacher": teacher,
        "week_data": week_data,
        "week_days": week_days,
        "week_start": week_start,
        "next_week_start": week_start + timedelta(days=7),
        "prev_week_start": prev_week_start,
        "can_go_prev": can_go_prev,
        "is_future_week": week_start > today,
        "today": today,
        "lesson_options": lesson_options,
        "selected_option": selected_option,
        "duration_minutes": duration_minutes,
        "viewer_timezone": viewer_tz_name,
        "tz_explicit": tz_explicit,
        "is_teacher_preview": is_teacher_preview,
    }


@require_GET
def availability_preview(request):
    """Render the public read-only Availability Preview (/book/) or redirect Students."""
    if (
        request.user.is_authenticated
        and getattr(request.user, "role", None) == request.user.Role.STUDENT
    ):
        forward_params = {}
        for key in ("lesson_option", "week_start", "start_at"):
            val = (request.GET.get(key) or "").strip()
            if val:
                forward_params[key] = val
        target = reverse("booking:student_booking")
        if forward_params:
            target = f"{target}?{urlencode(forward_params)}"
        return redirect(target)

    teacher = TeacherProfile.objects.select_related("user").first()
    prepare_public_csrf_token(request)
    preview_ctx = _resolve_preview_context(request, teacher)
    brand_title = resolve_brand_title(teacher) if teacher else get_default_site_name()
    context = {
        **preview_ctx,
        "reviews": _get_approved_reviews(teacher),
        "timezone_aliases": TIMEZONE_ALIASES,
        "timezone_choices": get_canonical_timezone_choices(),
        "seo_title": f"Availability Preview — {brand_title}",
        "seo_description": (
            f"Browse open 1-on-1 English lesson times with {teacher.display_name} "
            "in your local timezone."
            if teacher
            else "Browse open 1-on-1 English lesson times in your local timezone."
        ),
    }
    response = render(request, "portfolio/availability_preview.html", context)
    ensure_visitor_cookie(request, response)
    return response


@require_GET
def availability_preview_week_ajax(request):
    """Return rendered week columns JSON for /book/ option, week, and timezone updates."""
    teacher = TeacherProfile.objects.select_related("user").first()
    prepare_public_csrf_token(request)
    preview_ctx = _resolve_preview_context(request, teacher)
    html = render_to_string(
        "partials/_day_picker_columns.html",
        {
            "week_data": preview_ctx["week_data"],
            "preview_mode": True,
            "is_teacher_preview": preview_ctx["is_teacher_preview"],
        },
        request=request,
    )
    week_start = preview_ctx["week_start"]
    week_days = preview_ctx["week_days"]
    return JsonResponse(
        build_week_navigation_payload(
            html=html,
            week_start=week_start,
            week_days=week_days,
            today=preview_ctx["today"],
            viewer_timezone=preview_ctx["viewer_timezone"],
            duration_minutes=preview_ctx["duration_minutes"],
            extra={"lesson_option": preview_ctx["selected_option"]["key"]},
        )
    )


@require_GET
def visual_guide(request):
    """Render the public Visual Booking & Payment Guide with live teacher pricing context."""
    prepare_public_csrf_token(request)
    teacher = TeacherProfile.objects.select_related("user").first()
    tenant = get_default_tenant(teacher=teacher) if teacher else None

    lesson_price_50 = (
        teacher.lesson_price
        if teacher and teacher.lesson_price and teacher.lesson_price > 0
        else None
    )
    lesson_price_25 = (
        teacher.lesson_price_25
        if teacher and teacher.lesson_price_25 and teacher.lesson_price_25 > 0
        else None
    )
    offers_trial = bool(teacher and teacher.offers_trial)
    trial_is_free = offers_trial and _is_trial_free(teacher)
    trial_price = teacher.trial_price if offers_trial and not trial_is_free else None

    min_topup_amount = (
        tenant.min_topup_amount
        if tenant is not None
        else getattr(settings, "MIN_TOPUP_AMOUNT", Decimal("20.00"))
    )
    currency = tenant.default_currency if tenant is not None else "USD"
    guide_brand = resolve_brand_title(teacher) if teacher else get_default_site_name()
    seo_title = f"Visual Booking & Payment Guide — {guide_brand}"
    seo_description = (
        "Step-by-step visual guide to booking 1-on-1 English lessons, "
        "adding funds via USDT (BEP-20) or directly with your teacher, "
        "and using Lesson Packages."
    )

    context = {
        "teacher": teacher,
        "tenant": tenant,
        "reviews": _get_approved_reviews(teacher),
        "lesson_price_50": lesson_price_50,
        "lesson_price_25": lesson_price_25,
        "offers_trial": offers_trial,
        "trial_is_free": trial_is_free,
        "trial_price": trial_price,
        "min_topup_amount": min_topup_amount,
        "dust_threshold": get_dust_threshold(),
        "topup_expiry_hours": getattr(settings, "ORDER_EXPIRY_HOURS", 24),
        "currency": currency,
        "is_student": bool(
            request.user.is_authenticated
            and getattr(request.user, "role", None) == request.user.Role.STUDENT
        ),
        "payment_fallback_chat_url": build_payment_fallback_chat_url(
            request.user, teacher
        ),
        "seo_title": seo_title,
        "seo_description": seo_description,
    }
    response = render(request, "portfolio/guide.html", context)
    ensure_visitor_cookie(request, response)
    return response


def _get_legal_brand_and_contact():
    """Return (brand_title, contact_email) from the active TeacherProfile."""
    teacher = TeacherProfile.objects.select_related("user").first()
    brand_title = resolve_brand_title(teacher) if teacher else get_default_site_name()
    contact_email = (
        teacher.contact_email.strip() if teacher and teacher.contact_email else ""
    )
    return brand_title, contact_email


@require_GET
def terms_of_service(request):
    """Render the public Terms of Service & Financial Policy editorial page."""
    prepare_public_csrf_token(request)
    brand_title, contact_email = _get_legal_brand_and_contact()
    terms_markdown = load_terms_markdown()
    context = {
        "document_eyebrow": "Legal & Policies",
        "document_title": "Terms of Service & Financial Policy",
        "document_subtitle": (
            "Rules covering prepaid wallet credits, 24-hour lesson cancellations, "
            "48-hour dispute protection, lesson packages, and BEP-20 deposits."
        ),
        "document_meta": f"Version {extract_terms_version(terms_markdown)}",
        "document_html": render_terms_html(
            terms_markdown,
            brand_title=brand_title,
            contact_email=contact_email,
        ),
        "other_legal_label": "Read Privacy Policy",
        "other_legal_url": reverse("portfolio:privacy_policy"),
        "seo_title": f"Terms of Service — {brand_title}",
        "seo_description": (
            f"Terms of Service and financial policy for {brand_title}, including "
            "24-hour cancellation rules, wallet credit protection, and lesson packages."
        ),
    }
    response = render(request, "portfolio/legal_document.html", context)
    ensure_visitor_cookie(request, response)
    return response


@require_GET
def privacy_policy(request):
    """Render the public Privacy Policy editorial page."""
    prepare_public_csrf_token(request)
    brand_title, contact_email = _get_legal_brand_and_contact()
    context = {
        "document_eyebrow": "Legal & Privacy",
        "document_title": "Privacy Policy",
        "document_subtitle": (
            "How account details, lesson records, essential security cookies, "
            "and anonymous first-party analytics are handled."
        ),
        "document_meta": "First-party analytics retention: 180 days",
        "document_html": render_privacy_html(
            brand_title=brand_title,
            contact_email=contact_email,
        ),
        "other_legal_label": "Read Terms of Service",
        "other_legal_url": reverse("portfolio:terms_of_service"),
        "seo_title": f"Privacy Policy — {brand_title}",
        "seo_description": (
            f"Privacy policy for {brand_title} explaining PostgreSQL account storage, "
            "session and CSRF cookies, Brevo transactional emails, Sentry monitoring, "
            "and 180-day anonymous analytics retention."
        ),
    }
    response = render(request, "portfolio/legal_document.html", context)
    ensure_visitor_cookie(request, response)
    return response


def _build_teacher_account_context(
    request,
    *,
    form=None,
    password_form=None,
    open_change_email_modal: bool = False,
) -> dict:
    teacher = request.user.teacher_profile
    if form is None:
        form = TeacherAccountSettingsForm(user=request.user, profile=teacher)
    if password_form is None:
        password_form = StyledPasswordChangeForm(request.user)
    return {
        "form": form,
        "password_form": password_form,
        "active": "account",
        "open_change_email_modal": open_change_email_modal,
    }


@teacher_required
@require_GET
def teacher_analytics(request):
    """Render the dedicated Teacher Analytics page with the 7-step Student Journey funnel."""
    teacher = request.user.teacher_profile
    tenant = get_default_tenant(teacher=teacher)
    conversion_funnel = build_conversion_funnel_summary(tenant=tenant)
    return render(
        request,
        "portfolio/teacher_analytics.html",
        {
            "teacher": teacher,
            "conversion_funnel": conversion_funnel,
        },
    )


@teacher_required
def teacher_settings_account(request):
    teacher = request.user.teacher_profile
    open_change_email_modal = False
    if request.method == "POST":
        form = TeacherAccountSettingsForm(
            request.POST, request.FILES, user=request.user, profile=teacher
        )
        if form.is_valid():
            email_changed = form.save()
            if email_changed:
                transaction.on_commit(
                    lambda: safe_send_email_change_emails(request.user.pk)
                )
                messages.success(
                    request,
                    "Account settings updated. A confirmation email has been sent to your new address.",
                )
            else:
                messages.success(request, "Account settings updated.")
            return redirect("portfolio:teacher_settings_account")
        if form["email"].errors:
            open_change_email_modal = True
    else:
        form = TeacherAccountSettingsForm(user=request.user, profile=teacher)
    return render(
        request,
        "portfolio/teacher_settings_account.html",
        _build_teacher_account_context(
            request,
            form=form,
            open_change_email_modal=open_change_email_modal,
        ),
    )


@teacher_required
@require_POST
def teacher_change_password(request):
    password_form = StyledPasswordChangeForm(request.user, request.POST)
    if password_form.is_valid():
        user = password_form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "Password updated.")
        return redirect("portfolio:teacher_settings_account")

    return render(
        request,
        "portfolio/teacher_settings_account.html",
        _build_teacher_account_context(request, password_form=password_form),
    )


@teacher_required
def teacher_settings_portfolio(request):
    teacher = request.user.teacher_profile
    has_channel_formset_payload = (
        request.method == "POST" and "channels-TOTAL_FORMS" in request.POST
    )
    if request.method == "POST":
        form = TeacherPortfolioSettingsForm(
            request.POST, request.FILES, instance=teacher
        )
        channel_formset = (
            ContactChannelFormSet(request.POST, instance=teacher, prefix="channels")
            if has_channel_formset_payload
            else ContactChannelFormSet(instance=teacher, prefix="channels")
        )
        formset_valid = (
            channel_formset.is_valid() if has_channel_formset_payload else True
        )
        if form.is_valid() and formset_valid:
            with transaction.atomic():
                form.save()
                if has_channel_formset_payload:
                    channel_formset.save()
                    remaining = list(
                        teacher.contact_channels.order_by("sort_order", "id")
                    )
                    for idx, channel in enumerate(remaining):
                        if channel.sort_order != idx:
                            channel.sort_order = idx
                            channel.save(update_fields=["sort_order", "updated_at"])
            messages.success(request, "Portfolio updated.")
            return redirect("portfolio:teacher_settings_portfolio")
    else:
        form = TeacherPortfolioSettingsForm(instance=teacher)
        channel_formset = ContactChannelFormSet(instance=teacher, prefix="channels")

    active_channel_count = sum(
        1
        for ch_form in channel_formset.forms
        if not (
            ch_form.data.get(ch_form.add_prefix("DELETE"))
            if ch_form.is_bound
            else False
        )
    )
    certificates = teacher.certificates.all()
    cert_form = CertificateForm()

    return render(
        request,
        "portfolio/teacher_settings_portfolio.html",
        {
            "form": form,
            "channel_formset": channel_formset,
            "active_channel_count": active_channel_count,
            "max_contact_channels": MAX_CONTACT_CHANNELS,
            "channel_placeholders": CHANNEL_PLATFORM_PLACEHOLDERS,
            "certificates": certificates,
            "cert_form": cert_form,
            "active": "portfolio",
        },
    )


@teacher_required
@require_POST
def teacher_certificate_add(request):
    teacher = request.user.teacher_profile
    form = CertificateForm(request.POST)
    if form.is_valid():
        cert = form.save(commit=False)
        cert.teacher = teacher
        cert.save()
        return JsonResponse(
            {
                "id": cert.id,
                "title": cert.title,
                "issued_by": cert.issued_by,
                "issue_date": cert.issue_date.isoformat() if cert.issue_date else "",
            }
        )
    first_error = next(iter(form.errors.values()))[0]
    return JsonResponse({"error": first_error}, status=400)


@teacher_required
@require_POST
def teacher_certificate_delete(request, certificate_id):
    cert = get_object_or_404(
        Certificate, id=certificate_id, teacher=request.user.teacher_profile
    )
    cert.delete()
    return JsonResponse({"success": True})


@teacher_required
def teacher_settings_booking(request):
    teacher = request.user.teacher_profile
    next_url = request.POST.get("next") or request.GET.get("next")
    if request.method == "POST":
        form = TeacherBookingSettingsForm(request.POST, instance=teacher)
        if form.is_valid():
            form.save()
            messages.success(request, "Booking settings updated.")
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}
            ):
                return redirect(next_url)
            return redirect("portfolio:teacher_settings_booking")
    else:
        form = TeacherBookingSettingsForm(instance=teacher)

    return render(
        request,
        "portfolio/teacher_settings_booking.html",
        {
            "form": form,
            "active": "booking",
            "next": next_url,
        },
    )


@require_POST
def submit_guest_inquiry(request):
    """Persist a spam-protected Quick Contact GuestInquiry and notify the teacher by email."""
    teacher = TeacherProfile.objects.select_related("user").first()
    tenant = get_default_tenant(teacher=teacher) if teacher else None
    if teacher is None or tenant is None:
        return JsonResponse(
            {"error": "unavailable", "message": "Contact is not configured yet."},
            status=404,
        )

    client_ip = get_client_ip(request)
    allowed, retry_after = check_guest_inquiry_rate_limit(client_ip)
    if not allowed:
        return JsonResponse(
            {
                "error": "rate_limited",
                "retry_after": retry_after,
                "message": (
                    "Too many inquiries sent recently. Please wait a little while "
                    "or use one of the direct channels above."
                ),
            },
            status=429,
        )

    if (request.POST.get("website") or "").strip():
        return JsonResponse(
            {
                "error": "spam_detected",
                "message": "Unable to submit your inquiry. Please refresh and try again.",
            },
            status=400,
        )

    timing_ok, timing_reason = verify_guest_inquiry_timing_token(
        request.POST.get("timing_token")
    )
    if not timing_ok:
        return JsonResponse(
            {
                "error": f"timing_{timing_reason}",
                "message": "Please take a moment before submitting, or refresh the page and try again.",
            },
            status=400,
        )

    form = GuestInquiryForm(request.POST)
    if not form.is_valid():
        first_error = next(iter(form.errors.values()))[0]
        return JsonResponse(
            {
                "error": "validation_error",
                "message": first_error,
                "errors": form.errors,
            },
            status=400,
        )

    inquiry = create_guest_inquiry(
        tenant=tenant,
        name=form.cleaned_data["name"],
        contact=form.cleaned_data["contact"],
        topic=form.cleaned_data["topic"],
        message=form.cleaned_data["message"],
        on_saved=lambda _: record_guest_inquiry_attempt(client_ip),
    )

    minted_visitor = None
    if not is_teacher_request(request):
        visitor_uuid, minted_visitor = resolve_or_mint_visitor_id(request)
        inquiry_user = request.user if request.user.is_authenticated else None
        safe_record_backend_funnel_event(
            tenant=tenant,
            event_name=FunnelEvent.EventName.GUEST_INQUIRY_SENT,
            visitor_id=visitor_uuid,
            user=inquiry_user,
            request=request,
            prefer_signup_visitor=False,
            metadata={"topic": inquiry.topic},
        )

    response = JsonResponse(
        {
            "success": True,
            "inquiry_id": inquiry.id,
            "message": f"Thanks! {teacher.display_name} has received your message and will reply soon.",
        },
        status=201,
    )
    if minted_visitor is not None:
        set_visitor_cookie(request, response, minted_visitor)
    return response


@require_POST
def record_funnel_event_beacon(request):
    """Ingest CSRF-protected first-party frontend funnel beacons with strict PII guards."""
    try:
        payload, status_code, minted_visitor = handle_beacon_request(request)
    except BeaconValidationError as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    response = JsonResponse(payload, status=status_code)
    if minted_visitor is not None:
        set_visitor_cookie(request, response, minted_visitor)
    return response
