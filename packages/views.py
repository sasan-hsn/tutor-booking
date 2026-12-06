from datetime import datetime
from datetime import time as dt_time
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import (
    student_required,
    teacher_required,
    terms_accepted_required,
)
from accounts.legal import get_default_tenant, get_terms_gate_state
from booking.services import is_trial_eligible
from packages.exceptions import (
    PackageCancellationError,
    PackageOfferNotFoundError,
    StudentPackageNotFoundError,
    ZeroRefundCancellationError,
)
from packages.forms import (
    CustomPackageOfferForm,
    ExtendPackageExpiryForm,
    StandardPackageOfferForm,
)
from packages.models import PackageOffer, StudentPackage
from packages.services import (
    cancel_student_package,
    compute_checkout_preview_amounts,
    extend_package_expiry,
    get_authorized_package_offer,
    preview_package_cancellation,
    purchase_package_from_wallet,
    resolve_offer_price,
)
from payments.models import Order
from payments.services import (
    get_active_crypto_receiving_address,
    get_user_display_name,
    to_viewer_local,
)
from wallet.exceptions import InsufficientBalanceError, WalletFrozenError
from wallet.services import get_student_wallet_snapshot


def _resolve_active_tenant():
    return get_default_tenant()


def _build_checkout_preview_base(
    *,
    request,
    tenant,
    total_price: Decimal,
    checkout_kind: str,
    order_purpose: str,
) -> dict:
    snapshot = get_student_wallet_snapshot(request.user, request=request)
    amounts = compute_checkout_preview_amounts(
        total_price=total_price,
        available_balance=snapshot.available_balance,
    )
    terms_required, terms_accepted = get_terms_gate_state(
        request.user,
        tenant=tenant,
    )
    has_active_address = get_active_crypto_receiving_address(tenant) is not None
    return {
        "success": True,
        "checkout_kind": checkout_kind,
        "order_purpose": order_purpose,
        "currency": tenant.default_currency,
        "total_price": f"{amounts.total_price:.2f}",
        "available_balance": f"{amounts.available_balance:.2f}",
        "shortfall": f"{amounts.shortfall:.2f}",
        "order_amount": f"{amounts.order_amount:.2f}",
        "quick_fill_20_amount": "20.00",
        "wallet_covers_full": amounts.wallet_covers_full,
        "is_dust_floored": amounts.is_dust_floored,
        "offer_quick_fill_20": amounts.offer_quick_fill_20,
        "is_frozen": snapshot.is_frozen,
        "has_active_address": has_active_address,
        "terms_required": terms_required,
        "terms_accepted": terms_accepted,
        "terms_version": settings.TERMS_CURRENT_VERSION,
        "topup_initiate_url": reverse("wallet:student_topup_initiate"),
    }


def _serialize_clawback_preview(
    pkg: StudentPackage, *, include_student: bool = False
) -> dict:
    preview = preview_package_cancellation(pkg)
    payload = {
        "success": True,
        "package_id": pkg.id,
        "title": pkg.title,
        "status": pkg.status,
        "status_display": pkg.get_status_display(),
        "total_paid": f"{pkg.total_paid:.2f}",
        "used_credits": pkg.used_credits,
        "reserved_credits": pkg.reserved_credits,
        "available_credits": pkg.available_credits,
        "total_credits": pkg.total_credits,
        "regular_unit_price": f"{pkg.regular_unit_price_snapshot:.2f}",
        "used_at_regular": f"{preview.used_at_regular:.2f}",
        "remaining_value": f"{preview.remaining_value:.2f}",
        "refund_amount": f"{preview.refund_amount:.2f}",
        "discount_adjustment": f"{preview.clawback_amount:.2f}",
        "clawback_amount": f"{preview.clawback_amount:.2f}",
        "can_cancel": preview.can_cancel,
        "block_reason": preview.block_reason,
    }
    if include_student:
        payload["student_name"] = get_user_display_name(pkg.student)
    return payload


@student_required
@require_GET
def offer_checkout_preview(request, offer_id: int):
    tenant = _resolve_active_tenant()
    if tenant is None or not tenant.payments_enabled:
        return JsonResponse(
            {"success": False, "error": "Payments are not enabled for this workspace."},
            status=400,
        )

    try:
        offer = get_authorized_package_offer(
            tenant=tenant,
            student=request.user,
            offer_id=offer_id,
        )
        resolved = resolve_offer_price(offer)
    except PackageOfferNotFoundError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=404)
    except ValidationError as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        return JsonResponse({"success": False, "error": msg}, status=400)

    payload = _build_checkout_preview_base(
        request=request,
        tenant=tenant,
        total_price=resolved.total_price,
        checkout_kind="package",
        order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
    )
    payload.update(
        {
            "offer": {
                "id": offer.id,
                "title": offer.title,
                "description": offer.description,
                "lesson_count": offer.lesson_count,
                "duration_minutes": offer.duration_minutes,
                "validity_days": offer.validity_days,
                "unit_price": f"{resolved.unit_price:.2f}",
                "total_price": f"{resolved.total_price:.2f}",
                "is_exact_division": resolved.is_exact_division,
            },
            "wallet_purchase_url": reverse(
                "packages:purchase_from_wallet",
                kwargs={"offer_id": offer.id},
            ),
            "booking_url": reverse("booking:student_booking"),
            "packages_url": reverse("packages:student_packages"),
        }
    )
    return JsonResponse(payload)


@student_required
@require_GET
def single_lesson_checkout_preview(request, lesson_option: str):
    tenant = _resolve_active_tenant()
    if tenant is None or not tenant.payments_enabled:
        return JsonResponse(
            {"success": False, "error": "Payments are not enabled for this workspace."},
            status=400,
        )

    option = (lesson_option or "").strip()
    if option not in Order.ALLOWED_SINGLE_LESSON_OPTIONS:
        return JsonResponse(
            {"success": False, "error": "Invalid lesson option."},
            status=400,
        )

    teacher = tenant.teacher_profile
    if option == "trial":
        if not teacher.offers_trial:
            return JsonResponse(
                {
                    "success": False,
                    "error": "Trial lessons are not currently offered.",
                },
                status=400,
            )
        if teacher.trial_price is None or teacher.trial_price <= Decimal("0.00"):
            return JsonResponse(
                {
                    "success": False,
                    "error": "Free trial lessons can be booked directly without checkout.",
                },
                status=400,
            )
        if not is_trial_eligible(teacher, request.user):
            return JsonResponse(
                {"success": False, "error": "You are not eligible for a trial lesson."},
                status=400,
            )
        title = "Trial Lesson (25 min)"
        duration_minutes = 25
        lesson_price = teacher.trial_price.quantize(Decimal("0.01"))
    elif option == "regular_25":
        if teacher.lesson_price_25 is None or teacher.lesson_price_25 <= Decimal(
            "0.00"
        ):
            return JsonResponse(
                {"success": False, "error": "25-minute lesson rate is not configured."},
                status=400,
            )
        title = "1 Lesson (25 min)"
        duration_minutes = 25
        lesson_price = teacher.lesson_price_25.quantize(Decimal("0.01"))
    else:
        if teacher.lesson_price is None or teacher.lesson_price <= Decimal("0.00"):
            return JsonResponse(
                {"success": False, "error": "50-minute lesson rate is not configured."},
                status=400,
            )
        title = "1 Lesson (50 min)"
        duration_minutes = 50
        lesson_price = teacher.lesson_price.quantize(Decimal("0.01"))

    payload = _build_checkout_preview_base(
        request=request,
        tenant=tenant,
        total_price=lesson_price,
        checkout_kind="single_lesson",
        order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
    )
    payload.update(
        {
            "lesson_option": option,
            "title": title,
            "duration_minutes": duration_minutes,
            "booking_url": f"{reverse('booking:student_booking')}?lesson_option={option}",
        }
    )
    return JsonResponse(payload)


@student_required
@require_POST
@terms_accepted_required
def purchase_from_wallet(request, offer_id: int):
    tenant = _resolve_active_tenant()
    if tenant is None or not tenant.payments_enabled:
        return JsonResponse(
            {"success": False, "error": "Payments are not enabled for this workspace."},
            status=400,
        )

    try:
        pkg = purchase_package_from_wallet(
            tenant=tenant,
            student=request.user,
            offer_id=offer_id,
        )
    except PackageOfferNotFoundError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=404)
    except WalletFrozenError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=403)
    except InsufficientBalanceError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=402)
    except ValidationError as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        return JsonResponse({"success": False, "error": msg}, status=400)

    snapshot = get_student_wallet_snapshot(request.user)
    return JsonResponse(
        {
            "success": True,
            "student_package_id": pkg.id,
            "title": pkg.title,
            "total_credits": pkg.total_credits,
            "available_balance": f"{snapshot.available_balance:.2f}",
            "package_balance": f"{snapshot.package_balance:.2f}",
            "settled_balance": f"{snapshot.settled_balance:.2f}",
            "redirect_url": reverse("booking:student_booking"),
            "packages_url": reverse("packages:student_packages"),
        }
    )


def _format_package_deadline_display(
    pkg: StudentPackage, viewer_tz: ZoneInfo, now
) -> dict:
    if pkg.expires_at is None:
        return {
            "label": "No expiration",
            "in_grace": False,
            "effective_expires_local": None,
        }

    effective = pkg.effective_expires_at
    local_effective = to_viewer_local(effective, viewer_tz)
    in_grace = bool(
        pkg.grace_expires_at and now >= pkg.expires_at and now < pkg.grace_expires_at
    )
    remaining_seconds = max(0, int((effective - now).total_seconds()))
    days = remaining_seconds // 86400
    hours = (remaining_seconds % 86400) // 3600
    if effective <= now:
        countdown = "Expired"
    elif days > 0:
        countdown = f"{days}d {hours}h left"
    else:
        countdown = f"{max(1, hours)}h left"

    return {
        "label": local_effective.strftime("%b %d, %Y") if local_effective else "",
        "countdown": countdown,
        "in_grace": in_grace,
        "effective_expires_local": local_effective,
    }


@student_required
@require_GET
def student_packages(request):
    tenant = _resolve_active_tenant()
    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    now = timezone.now()

    packages_qs = (
        StudentPackage.objects.filter(tenant=tenant, student=request.user)
        .select_related("source_offer", "teacher")
        .order_by("-purchased_at", "-id")
        if tenant is not None
        else StudentPackage.objects.none()
    )

    package_items = []
    for pkg in packages_qs:
        preview = preview_package_cancellation(pkg, now=now)
        deadline_info = _format_package_deadline_display(pkg, viewer_tz, now)
        local_purchased = to_viewer_local(pkg.purchased_at, viewer_tz)
        lesson_option = "regular_25" if pkg.duration_minutes == 25 else "regular_50"
        usage_pct = (
            int(((pkg.used_credits + pkg.reserved_credits) * 100) / pkg.total_credits)
            if pkg.total_credits > 0
            else 0
        )
        package_items.append(
            {
                "package": pkg,
                "purchased_local": local_purchased,
                "deadline": deadline_info,
                "preview": preview,
                "usage_pct": min(100, usage_pct),
                "book_url": (
                    f"{reverse('booking:student_booking')}"
                    f"?lesson_option={lesson_option}&student_package_id={pkg.id}"
                ),
            }
        )

    terms_required, terms_accepted = get_terms_gate_state(
        request.user,
        tenant=tenant,
        only_if_payments_enabled=True,
    )
    return render(
        request,
        "packages/student_packages.html",
        {
            "package_items": package_items,
            "terms_required": terms_required,
            "terms_accepted": terms_accepted,
            "terms_version": settings.TERMS_CURRENT_VERSION,
        },
    )


@student_required
@require_GET
def student_package_clawback_preview(request, package_id: int):
    tenant = _resolve_active_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "Package not found."}, status=404
        )

    pkg = StudentPackage.objects.filter(
        pk=package_id,
        tenant=tenant,
        student=request.user,
    ).first()
    if pkg is None:
        return JsonResponse(
            {"success": False, "error": "Package not found."}, status=404
        )

    payload = _serialize_clawback_preview(pkg, include_student=False)
    payload["cancel_url"] = reverse(
        "packages:student_package_cancel",
        kwargs={"package_id": pkg.id},
    )
    return JsonResponse(payload)


@student_required
@require_POST
@terms_accepted_required
def student_package_cancel(request, package_id: int):
    tenant = _resolve_active_tenant()
    if tenant is None:
        return JsonResponse(
            {"success": False, "error": "Package not found."}, status=404
        )

    pkg = StudentPackage.objects.filter(
        pk=package_id,
        tenant=tenant,
        student=request.user,
    ).first()
    if pkg is None:
        return JsonResponse(
            {"success": False, "error": "Package not found."}, status=404
        )

    try:
        result = cancel_student_package(
            tenant=tenant,
            package=pkg,
            student=request.user,
        )
    except StudentPackageNotFoundError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=404)
    except (ZeroRefundCancellationError, PackageCancellationError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

    snapshot = get_student_wallet_snapshot(request.user)
    return JsonResponse(
        {
            "success": True,
            "package_id": result.student_package.id,
            "status": result.student_package.status,
            "status_display": result.student_package.get_status_display(),
            "refund_amount": f"{result.refund_amount:.2f}",
            "discount_adjustment": f"{result.clawback_amount:.2f}",
            "available_balance": f"{snapshot.available_balance:.2f}",
            "package_balance": f"{snapshot.package_balance:.2f}",
            "settled_balance": f"{snapshot.settled_balance:.2f}",
        }
    )


def _get_teacher_tenant(request):
    from accounts.models import Tenant

    teacher = request.user.teacher_profile
    tenant = Tenant.objects.filter(teacher_profile=teacher).first()
    return teacher, tenant


def _build_teacher_packages_context(request, *, custom_form=None):
    teacher, tenant = _get_teacher_tenant(request)
    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    now = timezone.now()

    standard_items = []
    custom_items = []
    if tenant is not None:
        standard_qs = PackageOffer.objects.filter(
            tenant=tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
        ).order_by("duration_minutes", "lesson_count", "id")
        for offer in standard_qs:
            try:
                resolved = resolve_offer_price(offer, teacher=teacher)
            except ValidationError:
                resolved = None
            standard_items.append(
                {
                    "offer": offer,
                    "resolved": resolved,
                    "form": StandardPackageOfferForm(
                        instance=offer,
                        teacher=teacher,
                        prefix=f"std_{offer.id}",
                    ),
                }
            )

        custom_qs = (
            PackageOffer.objects.filter(
                tenant=tenant,
                offer_kind=PackageOffer.OfferKind.CUSTOM,
            )
            .prefetch_related("eligible_students")
            .order_by("-is_active", "sort_order", "-id")
        )
        for offer in custom_qs:
            try:
                resolved = resolve_offer_price(offer, teacher=teacher)
            except ValidationError:
                resolved = None
            custom_items.append(
                {
                    "offer": offer,
                    "resolved": resolved,
                    "eligible_names": [
                        get_user_display_name(u) for u in offer.eligible_students.all()
                    ],
                }
            )

    filter_student_id = (request.GET.get("student") or "").strip()
    filter_status = (request.GET.get("status") or "").strip().upper()
    active_tab = "students" if request.GET.get("tab") == "students" else "offers"

    student_packages_qs = (
        StudentPackage.objects.filter(tenant=tenant)
        .select_related("student", "source_offer")
        .order_by("-purchased_at", "-id")
        if tenant is not None
        else StudentPackage.objects.none()
    )
    if filter_student_id.isdigit():
        student_packages_qs = student_packages_qs.filter(
            student_id=int(filter_student_id)
        )
        active_tab = "students"
    if filter_status in StudentPackage.Status.values:
        student_packages_qs = student_packages_qs.filter(status=filter_status)
        active_tab = "students"

    student_package_rows = []
    for pkg in student_packages_qs:
        deadline_info = _format_package_deadline_display(pkg, viewer_tz, now)
        local_purchased = to_viewer_local(pkg.purchased_at, viewer_tz)
        can_extend = (
            pkg.status
            not in (
                StudentPackage.Status.CANCELLED_REFUNDED,
                StudentPackage.Status.EXHAUSTED,
            )
            and pkg.forfeited_at is None
            and pkg.expires_at is not None
        )
        min_extend_date = (
            max(now, pkg.expires_at).astimezone(viewer_tz).date()
            + timezone.timedelta(days=1)
            if pkg.expires_at is not None
            else None
        )
        student_package_rows.append(
            {
                "package": pkg,
                "student_name": get_user_display_name(pkg.student),
                "purchased_local": local_purchased,
                "deadline": deadline_info,
                "can_extend": can_extend,
                "min_extend_date": (
                    min_extend_date.isoformat() if min_extend_date else ""
                ),
            }
        )

    User = get_user_model()
    filter_students = (
        User.objects.filter(student_packages__tenant=tenant)
        .distinct()
        .order_by("first_name", "last_name", "username")
        if tenant is not None
        else User.objects.none()
    )

    return {
        "teacher": teacher,
        "tenant": tenant,
        "standard_items": standard_items,
        "custom_items": custom_items,
        "custom_form": custom_form
        or CustomPackageOfferForm(tenant=tenant, teacher=teacher),
        "student_package_rows": student_package_rows,
        "filter_students": filter_students,
        "filter_student_id": filter_student_id,
        "filter_status": filter_status,
        "status_choices": StudentPackage.Status.choices,
        "active_tab": active_tab,
    }


@teacher_required
@require_GET
def teacher_packages(request):
    context = _build_teacher_packages_context(request)
    return render(request, "packages/teacher_packages.html", context)


@teacher_required
@require_POST
def teacher_standard_offer_update(request, offer_id: int):
    teacher, tenant = _get_teacher_tenant(request)
    offer = get_object_or_404(
        PackageOffer,
        pk=offer_id,
        tenant=tenant,
        offer_kind=PackageOffer.OfferKind.STANDARD,
    )
    form = StandardPackageOfferForm(
        request.POST,
        instance=offer,
        teacher=teacher,
        prefix=f"std_{offer.id}",
    )
    if form.is_valid():
        form.save()
        messages.success(request, f"Updated {offer.title}.")
    else:
        first_err = next(iter(form.errors.values()))[0]
        messages.error(request, f"Could not update {offer.title}: {first_err}")
    return redirect("packages:teacher_packages")


@teacher_required
@require_POST
def teacher_custom_offer_create(request):
    teacher, tenant = _get_teacher_tenant(request)
    form = CustomPackageOfferForm(
        request.POST,
        tenant=tenant,
        teacher=teacher,
    )
    if form.is_valid():
        offer = form.save(commit=False)
        offer.tenant = tenant
        offer.teacher = teacher
        offer.offer_kind = PackageOffer.OfferKind.CUSTOM
        offer.save()
        form.save_m2m()
        messages.success(request, f"Created offer '{offer.title}'.")
        return redirect("packages:teacher_packages")

    context = _build_teacher_packages_context(request, custom_form=form)
    context["open_custom_modal"] = True
    return render(request, "packages/teacher_packages.html", context, status=400)


@teacher_required
def teacher_custom_offer_update(request, offer_id: int):
    teacher, tenant = _get_teacher_tenant(request)
    offer = get_object_or_404(
        PackageOffer,
        pk=offer_id,
        tenant=tenant,
        offer_kind=PackageOffer.OfferKind.CUSTOM,
    )
    if request.method == "POST":
        form = CustomPackageOfferForm(
            request.POST,
            instance=offer,
            tenant=tenant,
            teacher=teacher,
        )
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated offer '{offer.title}'.")
            return redirect("packages:teacher_packages")
    else:
        form = CustomPackageOfferForm(
            instance=offer,
            tenant=tenant,
            teacher=teacher,
        )
    return render(
        request,
        "packages/teacher_custom_offer_edit.html",
        {"form": form, "offer": offer},
    )


@teacher_required
@require_POST
def teacher_offer_toggle_active(request, offer_id: int):
    _, tenant = _get_teacher_tenant(request)
    offer = get_object_or_404(
        PackageOffer,
        pk=offer_id,
        tenant=tenant,
    )
    offer.is_active = not offer.is_active
    offer.save(update_fields=["is_active", "updated_at"])
    if request.headers.get(
        "x-requested-with"
    ) == "XMLHttpRequest" or "application/json" in (
        request.headers.get("accept") or ""
    ):
        return JsonResponse(
            {
                "success": True,
                "offer_id": offer.id,
                "is_active": offer.is_active,
            }
        )
    messages.success(
        request,
        f"{offer.title} is now {'active' if offer.is_active else 'inactive'}.",
    )
    return redirect("packages:teacher_packages")


@teacher_required
@require_POST
def teacher_extend_package_expiry(request, package_id: int):
    _, tenant = _get_teacher_tenant(request)
    pkg = get_object_or_404(
        StudentPackage,
        pk=package_id,
        tenant=tenant,
    )
    form = ExtendPackageExpiryForm(request.POST)
    if not form.is_valid():
        first_err = next(iter(form.errors.values()))[0]
        return JsonResponse({"success": False, "error": first_err}, status=400)

    viewer_tz = ZoneInfo(getattr(request.user, "timezone", "UTC") or "UTC")
    new_date = form.cleaned_data["new_expires_date"]
    new_expires_at = datetime.combine(new_date, dt_time(23, 59, 59), tzinfo=viewer_tz)
    try:
        log = extend_package_expiry(
            tenant=tenant,
            package=pkg,
            actor=request.user,
            new_expires_at=new_expires_at,
            reason=form.cleaned_data["reason"],
        )
    except (ValidationError, StudentPackageNotFoundError) as exc:
        msg = exc.message if hasattr(exc, "message") else str(exc)
        return JsonResponse({"success": False, "error": msg}, status=400)

    local_new = to_viewer_local(pkg.expires_at, viewer_tz)
    return JsonResponse(
        {
            "success": True,
            "package_id": pkg.id,
            "log_id": log.id,
            "status": pkg.status,
            "status_display": pkg.get_status_display(),
            "expires_at_display": local_new.strftime("%b %d, %Y") if local_new else "",
        }
    )


@teacher_required
@require_GET
def teacher_package_clawback_preview(request, package_id: int):
    _, tenant = _get_teacher_tenant(request)
    pkg = get_object_or_404(
        StudentPackage.objects.select_related("student"),
        pk=package_id,
        tenant=tenant,
    )
    return JsonResponse(_serialize_clawback_preview(pkg, include_student=True))
