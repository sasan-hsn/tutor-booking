from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.decorators import teacher_required
from accounts.legal import (
    get_default_tenant,
    get_terms_gate_state,
    load_terms_markdown,
    render_terms_html,
)
from accounts.models import User
from accounts.tasks import safe_send_email_change_emails
from booking.models import Review
from booking.services import is_trial_eligible
from packages.models import PackageOffer
from packages.services import resolve_offer_price
from payments.services import (
    get_active_crypto_receiving_address,
    is_crypto_ingestion_enabled,
)
from wallet.services import get_student_wallet_snapshot

from .forms import (
    CertificateForm,
    TeacherAccountSettingsForm,
    TeacherBookingSettingsForm,
    TeacherPortfolioSettingsForm,
)
from .models import Certificate, TeacherProfile


def _format_percent_badge(percent: Decimal) -> str:
    if percent <= Decimal("0.00"):
        return ""
    formatted = f"{percent.quantize(Decimal('0.01')):.2f}".rstrip("0").rstrip(".")
    return f"{formatted}% OFF"


def _build_storefront_offer_card(
    offer: PackageOffer, teacher: TeacherProfile
) -> dict | None:
    try:
        resolved = resolve_offer_price(offer, teacher=teacher)
    except ValidationError:
        return None

    discount_badge = ""
    if offer.pricing_mode == PackageOffer.PricingMode.DISCOUNT_PERCENT:
        if offer.discount_percent is not None and offer.discount_percent > Decimal(
            "0.00"
        ):
            discount_badge = _format_percent_badge(offer.discount_percent)
    elif offer.pricing_mode == PackageOffer.PricingMode.FIXED_PRICE:
        regular_total = (resolved.regular_unit_price * offer.lesson_count).quantize(
            Decimal("0.01")
        )
        if regular_total > resolved.total_price and regular_total > Decimal("0.00"):
            savings_pct = (
                (regular_total - resolved.total_price)
                * Decimal("100.00")
                / regular_total
            ).quantize(Decimal("0.01"))
            discount_badge = _format_percent_badge(savings_pct)

    return {
        "offer": offer,
        "unit_price": resolved.unit_price,
        "total_price": resolved.total_price,
        "regular_unit_price": resolved.regular_unit_price,
        "is_exact_division": resolved.is_exact_division,
        "discount_badge": discount_badge,
    }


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
    payments_enabled = bool(tenant and tenant.payments_enabled)
    storefront_checkout_enabled = bool(
        payments_enabled and teacher and teacher.booking_complete
    )
    is_student = bool(
        request.user.is_authenticated and request.user.role == User.Role.STUDENT
    )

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

    offers_50 = []
    offers_25 = []
    private_offers = []
    if teacher and tenant and storefront_checkout_enabled:
        public_qs = PackageOffer.objects.filter(
            tenant=tenant,
            is_active=True,
            visibility=PackageOffer.Visibility.PUBLIC,
        ).order_by("sort_order", "lesson_count", "id")
        for offer in public_qs:
            card = _build_storefront_offer_card(offer, teacher)
            if card is None:
                continue
            if offer.duration_minutes == 50:
                offers_50.append(card)
            elif offer.duration_minutes == 25:
                offers_25.append(card)

        if is_student:
            private_qs = PackageOffer.objects.filter(
                tenant=tenant,
                is_active=True,
                visibility=PackageOffer.Visibility.PRIVATE,
                eligible_students=request.user,
            ).order_by("sort_order", "id")
            for offer in private_qs:
                card = _build_storefront_offer_card(offer, teacher)
                if card is not None:
                    private_offers.append(card)

    auto_buy_offer_id = None
    auto_buy_single = None
    checkout_context = {}
    if is_student and storefront_checkout_enabled:
        raw_offer = (request.GET.get("buy_offer") or "").strip()
        if raw_offer.isdigit() and int(raw_offer) > 0:
            auto_buy_offer_id = int(raw_offer)
        raw_single = (request.GET.get("buy_single") or "").strip()
        if raw_single in ("trial", "regular_25", "regular_50"):
            auto_buy_single = raw_single

        terms_required, terms_accepted = get_terms_gate_state(
            request.user,
            tenant=tenant,
        )
        checkout_context = {
            "wallet_snapshot": get_student_wallet_snapshot(
                request.user, request=request
            ),
            "terms_required": terms_required,
            "terms_accepted": terms_accepted,
            "terms_version": settings.TERMS_CURRENT_VERSION,
            "terms_html": render_terms_html(load_terms_markdown()),
            "topup_has_active_address": get_active_crypto_receiving_address(tenant)
            is not None,
            "topup_min_amount": tenant.min_topup_amount,
            "topup_expiry_hours": getattr(settings, "ORDER_EXPIRY_HOURS", 24),
            "ingestion_enabled": is_crypto_ingestion_enabled(tenant),
            "max_txid_attempts": int(
                getattr(settings, "MAX_TXID_ATTEMPTS_PER_ORDER", 5)
            ),
        }

    context = {
        "teacher": teacher,
        "tenant": tenant,
        "payments_enabled": payments_enabled,
        "storefront_checkout_enabled": storefront_checkout_enabled,
        "is_student": is_student,
        "certificates": certificates,
        "hero_subtext": hero_subtext,
        "reviews": reviews,
        "show_trial_cta": show_trial_cta,
        "trial_is_free": trial_is_free,
        "offers_50": offers_50,
        "offers_25": offers_25,
        "private_offers": private_offers,
        "auto_buy_offer_id": auto_buy_offer_id,
        "auto_buy_single": auto_buy_single,
        **checkout_context,
    }
    return render(request, "portfolio/home.html", context)


@teacher_required
def teacher_settings_account(request):
    teacher = request.user.teacher_profile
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
    else:
        form = TeacherAccountSettingsForm(user=request.user, profile=teacher)
    return render(
        request,
        "portfolio/teacher_settings_account.html",
        {"form": form, "active": "account"},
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
