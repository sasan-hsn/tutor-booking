import re
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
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
from accounts.tasks import safe_send_email_change_emails
from booking.models import Review
from booking.services import is_trial_eligible
from packages.services import (
    build_payment_fallback_chat_url,
    build_storefront_offer_context,
    get_dust_threshold,
)

from .forms import (
    CertificateForm,
    TeacherAccountSettingsForm,
    TeacherBookingSettingsForm,
    TeacherPortfolioSettingsForm,
)
from .models import Certificate, TeacherProfile
from .seo import DEFAULT_SEO_DESCRIPTION, DEFAULT_SEO_TITLE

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
    seo_title = (
        f"English with {teacher.display_name} — 1-on-1 Online English Tutor"
        if teacher
        else DEFAULT_SEO_TITLE
    )
    seo_description = (
        teacher.headline.strip()
        if teacher and teacher.headline and teacher.headline.strip()
        else DEFAULT_SEO_DESCRIPTION
    )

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
        "seo_title": seo_title,
        "seo_description": seo_description,
        **storefront_ctx,
    }
    return render(request, "portfolio/home.html", context)


@require_GET
def visual_guide(request):
    """Render the public Visual Booking & Payment Guide with live teacher pricing context."""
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
    guide_brand = (
        f"English with {teacher.display_name}" if teacher else "English with Mary"
    )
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
    return render(request, "portfolio/guide.html", context)


def _get_legal_brand_and_contact():
    """Return (brand_title, contact_email) from the active TeacherProfile."""
    teacher = TeacherProfile.objects.select_related("user").first()
    brand_title = (
        f"English with {teacher.display_name}" if teacher else DEFAULT_SEO_TITLE
    )
    contact_email = (
        teacher.contact_email.strip() if teacher and teacher.contact_email else ""
    )
    return brand_title, contact_email


@require_GET
def terms_of_service(request):
    """Render the public Terms of Service & Financial Policy editorial page."""
    brand_title, _ = _get_legal_brand_and_contact()
    terms_markdown = load_terms_markdown()
    context = {
        "document_eyebrow": "Legal & Policies",
        "document_title": "Terms of Service & Financial Policy",
        "document_subtitle": (
            "Rules covering prepaid wallet credits, 24-hour lesson cancellations, "
            "48-hour dispute protection, lesson packages, and BEP-20 deposits."
        ),
        "document_meta": f"Version {extract_terms_version(terms_markdown)}",
        "document_html": render_terms_html(terms_markdown),
        "other_legal_label": "Read Privacy Policy",
        "other_legal_url": reverse("portfolio:privacy_policy"),
        "seo_title": f"Terms of Service — {brand_title}",
        "seo_description": (
            f"Terms of Service and financial policy for {brand_title}, including "
            "24-hour cancellation rules, wallet credit protection, and lesson packages."
        ),
    }
    return render(request, "portfolio/legal_document.html", context)


@require_GET
def privacy_policy(request):
    """Render the public Privacy Policy editorial page."""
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
    return render(request, "portfolio/legal_document.html", context)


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
    if request.method == "POST":
        form = TeacherPortfolioSettingsForm(
            request.POST, request.FILES, instance=teacher
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Portfolio updated.")
            return redirect("portfolio:teacher_settings_portfolio")
    else:
        form = TeacherPortfolioSettingsForm(instance=teacher)

    certificates = teacher.certificates.all()
    cert_form = CertificateForm()

    return render(
        request,
        "portfolio/teacher_settings_portfolio.html",
        {
            "form": form,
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
