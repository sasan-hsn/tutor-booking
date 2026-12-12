import re
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.decorators import teacher_required
from accounts.forms import StyledPasswordChangeForm
from accounts.legal import get_default_tenant
from accounts.tasks import safe_send_email_change_emails
from booking.models import Review
from booking.services import is_trial_eligible
from packages.services import build_storefront_offer_context

from .forms import (
    CertificateForm,
    TeacherAccountSettingsForm,
    TeacherBookingSettingsForm,
    TeacherPortfolioSettingsForm,
)
from .models import Certificate, TeacherProfile

_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}


def extract_youtube_id(url: str | None) -> str | None:
    """Extract an 11-char YouTube video ID from watch, youtu.be, embed, or shorts URLs."""
    if not url or not isinstance(url, str):
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    path_parts = [part for part in parsed.path.split("/") if part]

    candidate = None
    if host in ("youtu.be", "www.youtu.be"):
        candidate = path_parts[0] if path_parts else None
    elif host in _YOUTUBE_HOSTS:
        if parsed.path == "/watch" or (path_parts and path_parts[0] == "watch"):
            candidate = parse_qs(parsed.query).get("v", [None])[0]
        elif len(path_parts) >= 2 and path_parts[0] in ("embed", "shorts"):
            candidate = path_parts[1]

    if candidate and _YOUTUBE_ID_RE.match(candidate):
        return candidate
    return None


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
    reviews = (
        Review.objects.filter(
            is_approved=True,
            booking__teacher=teacher,
        )
        .exclude(comment__isnull=True)
        .exclude(comment__exact="")
        .select_related("student")[:6]
        if teacher
        else Review.objects.none()
    )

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
        trial_is_free = teacher.trial_price is None or teacher.trial_price == Decimal(
            "0.00"
        )
        if is_student:
            show_trial_cta = is_trial_eligible(teacher, request.user)
        else:
            show_trial_cta = True

    intro_youtube_id = extract_youtube_id(teacher.intro_video_url) if teacher else None

    context = {
        "teacher": teacher,
        "tenant": tenant,
        "certificates": certificates,
        "hero_subtext": hero_subtext,
        "intro_youtube_id": intro_youtube_id,
        "reviews": reviews,
        "show_trial_cta": show_trial_cta,
        "trial_is_free": trial_is_free,
        **storefront_ctx,
    }
    return render(request, "portfolio/home.html", context)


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
