import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Optional
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant
from notifications.models import Notification
from notifications.services import create_and_send_notification
from packages.exceptions import (
    PackageCancellationError,
    PackageOfferNotFoundError,
    StudentPackageNotFoundError,
    ZeroRefundCancellationError,
)
from packages.models import PackageOffer, StudentPackage, StudentPackageExpiryLog
from wallet.exceptions import InsufficientBalanceError, WalletFrozenError
from wallet.models import LedgerEntry, Wallet
from wallet.services import (
    consume_package_funds,
    get_or_create_wallet,
    lock_package_funds,
    release_package_funds,
)

if TYPE_CHECKING:
    from accounts.models import User
    from payments.models import Order, Payment
    from portfolio.models import TeacherProfile


STANDARD_PACKAGE_TIERS: tuple[dict, ...] = (
    {
        "title": "5-Lesson Pack (50 min)",
        "duration_minutes": 50,
        "lesson_count": 5,
        "discount_percent": Decimal("5.00"),
        "validity_days": 90,
        "sort_order": 10,
    },
    {
        "title": "10-Lesson Pack (50 min)",
        "duration_minutes": 50,
        "lesson_count": 10,
        "discount_percent": Decimal("10.00"),
        "validity_days": 180,
        "sort_order": 20,
    },
    {
        "title": "10-Lesson Pack (25 min)",
        "duration_minutes": 25,
        "lesson_count": 10,
        "discount_percent": Decimal("5.00"),
        "validity_days": 90,
        "sort_order": 30,
    },
    {
        "title": "20-Lesson Pack (25 min)",
        "duration_minutes": 25,
        "lesson_count": 20,
        "discount_percent": Decimal("10.00"),
        "validity_days": 180,
        "sort_order": 40,
    },
)


@dataclass(frozen=True)
class ResolvedOfferPrice:
    unit_price: Decimal
    total_price: Decimal
    regular_unit_price: Decimal
    is_exact_division: bool


def get_dust_threshold() -> Decimal:
    """Delegate single-source-of-truth dust floor to payments.services."""
    from payments.services import get_dust_threshold as _get_dust_threshold

    return _get_dust_threshold()


_dust_threshold = get_dust_threshold


def get_teacher_base_rate(
    teacher: "TeacherProfile",
    duration_minutes: int,
) -> Decimal | None:
    if duration_minutes == 50:
        return teacher.lesson_price
    if duration_minutes == 25:
        return teacher.lesson_price_25
    raise ValidationError(f"Unsupported lesson duration: {duration_minutes} minutes.")


def resolve_offer_price(
    offer: PackageOffer,
    teacher: "TeacherProfile | None" = None,
) -> ResolvedOfferPrice:
    """
    Resolve unit and total price for a PackageOffer against the teacher's regular rate.
    Enforces base_rate > 0, total_price >= DUST_THRESHOLD ($1.00), and
    fixed_total_price <= lesson_count * base_rate.
    """
    target_teacher = teacher or offer.teacher
    base_rate = get_teacher_base_rate(target_teacher, offer.duration_minutes)
    if base_rate is None or base_rate <= Decimal("0.00"):
        raise ValidationError(
            f"Teacher regular rate for {offer.duration_minutes}-minute lessons must be greater than zero."
        )

    regular_unit_price = base_rate.quantize(Decimal("0.01"))
    dust_floor = _dust_threshold()

    if offer.pricing_mode == PackageOffer.PricingMode.DISCOUNT_PERCENT:
        if offer.discount_percent is None:
            raise ValidationError("Discount percent is required.")
        if offer.discount_percent < Decimal("0.00") or offer.discount_percent > Decimal(
            "90.00"
        ):
            raise ValidationError("Discount percent must be between 0.00 and 90.00.")

        unit_price = (
            regular_unit_price
            * (Decimal("100.00") - offer.discount_percent)
            / Decimal("100.00")
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total_price = (unit_price * offer.lesson_count).quantize(Decimal("0.01"))
        is_exact_division = True
    elif offer.pricing_mode == PackageOffer.PricingMode.FIXED_PRICE:
        if offer.fixed_total_price is None:
            raise ValidationError("Fixed total price is required.")
        total_price = offer.fixed_total_price.quantize(Decimal("0.01"))
        max_total = (regular_unit_price * offer.lesson_count).quantize(Decimal("0.01"))
        if total_price < dust_floor:
            raise ValidationError(
                f"Package total price must be at least ${dust_floor}."
            )
        if total_price > max_total:
            raise ValidationError(
                f"Fixed total price (${total_price}) cannot exceed regular total (${max_total})."
            )
        unit_price = (total_price / Decimal(offer.lesson_count)).quantize(
            Decimal("0.01"), rounding=ROUND_DOWN
        )
        is_exact_division = (unit_price * offer.lesson_count) == total_price
    else:
        raise ValidationError(f"Unsupported pricing mode: {offer.pricing_mode!r}.")

    if total_price < dust_floor:
        raise ValidationError(
            f"Resolved package total price (${total_price}) must be at least ${dust_floor}."
        )

    return ResolvedOfferPrice(
        unit_price=unit_price,
        total_price=total_price,
        regular_unit_price=regular_unit_price,
        is_exact_division=is_exact_division,
    )


def seed_standard_package_offers(teacher: "TeacherProfile") -> list[PackageOffer]:
    """
    Idempotently seed the 4 default STANDARD PackageOffer tiers for a teacher's tenant.
    Preserves any existing STANDARD offer customizations without overwriting them.
    """
    tenant = Tenant.objects.filter(teacher_profile=teacher).first()
    if tenant is None:
        return []

    seeded: list[PackageOffer] = []
    for spec in STANDARD_PACKAGE_TIERS:
        lookup = {
            "tenant": tenant,
            "offer_kind": PackageOffer.OfferKind.STANDARD,
            "duration_minutes": spec["duration_minutes"],
            "lesson_count": spec["lesson_count"],
        }
        defaults = {
            "teacher": teacher,
            "title": spec["title"],
            "lesson_format": PackageOffer.LessonFormat.ONE_ON_ONE,
            "pricing_mode": PackageOffer.PricingMode.DISCOUNT_PERCENT,
            "discount_percent": spec["discount_percent"],
            "validity_days": spec["validity_days"],
            "visibility": PackageOffer.Visibility.PUBLIC,
            "is_active": True,
            "sort_order": spec["sort_order"],
        }
        try:
            with transaction.atomic():
                offer, _ = PackageOffer.objects.get_or_create(
                    **lookup,
                    defaults=defaults,
                )
        except IntegrityError:
            offer = PackageOffer.objects.get(**lookup)
        seeded.append(offer)
    return seeded


def get_authorized_package_offer(
    *,
    tenant: Tenant,
    student: "User",
    offer_id: int,
) -> PackageOffer:
    """
    Resolve an active, tenant-scoped PackageOffer authorized for `student`.
    Raises PackageOfferNotFoundError (HTTP 404) when missing, cross-tenant,
    inactive, or PRIVATE without student membership to prevent ID enumeration.
    """
    offer = (
        PackageOffer.objects.select_related("teacher", "tenant")
        .filter(pk=offer_id, tenant=tenant, is_active=True)
        .first()
    )
    if offer is None:
        raise PackageOfferNotFoundError("Package offer not found.")

    if offer.visibility == PackageOffer.Visibility.PRIVATE:
        if (
            student is None
            or not offer.eligible_students.filter(pk=student.pk).exists()
        ):
            raise PackageOfferNotFoundError("Package offer not found.")

    return offer


def build_checkout_snapshot(
    *,
    offer: PackageOffer,
    resolved: ResolvedOfferPrice,
    currency: str,
    prior_available_balance: Decimal,
    expected_shortfall: Decimal,
) -> dict:
    """Build the immutable Order.locked_checkout_snapshot dictionary for a package offer."""
    return {
        "offer_id": offer.id,
        "title": offer.title,
        "lesson_format": offer.lesson_format,
        "duration_minutes": offer.duration_minutes,
        "lesson_count": offer.lesson_count,
        "total_price": f"{resolved.total_price:.2f}",
        "unit_price": f"{resolved.unit_price:.2f}",
        "regular_unit_price": f"{resolved.regular_unit_price:.2f}",
        "validity_days": offer.validity_days,
        "currency": currency,
        "prior_available_balance": f"{prior_available_balance:.2f}",
        "expected_shortfall": f"{expected_shortfall:.2f}",
        "pricing_mode": offer.pricing_mode,
        "discount_percent": (
            f"{offer.discount_percent:.2f}"
            if offer.discount_percent is not None
            else None
        ),
        "captured_at": timezone.now().isoformat(),
    }


def _compute_hybrid_shortfall_order_amount(
    *,
    total_price: Decimal,
    available_balance: Decimal,
    use_quick_fill_20: bool,
    already_covered_msg: str,
) -> tuple[Decimal, Decimal]:
    """
    Compute (shortfall, order_amount) for hybrid Wallet + USDT checkouts.
    Rejects zero/negative shortfalls (when available_balance covers total_price)
    and floors positive sub-$1.00 shortfalls to DUST_THRESHOLD ($1.00).
    """
    shortfall = (total_price - available_balance).quantize(Decimal("0.01"))
    if shortfall <= Decimal("0.00"):
        raise ValidationError(already_covered_msg)

    order_amount = max(shortfall, _dust_threshold())
    if use_quick_fill_20 and shortfall < Decimal("10.00"):
        order_amount = max(order_amount, Decimal("20.00"))
    return shortfall, order_amount


@dataclass(frozen=True)
class CheckoutAmountsPreview:
    total_price: Decimal
    available_balance: Decimal
    shortfall: Decimal
    order_amount: Decimal
    remaining_after_purchase: Decimal
    wallet_covers_full: bool
    is_dust_floored: bool
    offer_quick_fill_20: bool


def compute_checkout_preview_amounts(
    *,
    total_price: Decimal,
    available_balance: Decimal,
) -> CheckoutAmountsPreview:
    """Compute wallet coverage, shortfall, dust floor, and $20 quick-fill flags for checkout UI."""
    clean_total = total_price.quantize(Decimal("0.01"))
    clean_avail = available_balance.quantize(Decimal("0.01"))
    shortfall = max(Decimal("0.00"), clean_total - clean_avail).quantize(
        Decimal("0.01")
    )
    if shortfall <= Decimal("0.00"):
        return CheckoutAmountsPreview(
            total_price=clean_total,
            available_balance=clean_avail,
            shortfall=Decimal("0.00"),
            order_amount=Decimal("0.00"),
            remaining_after_purchase=(clean_avail - clean_total).quantize(
                Decimal("0.01")
            ),
            wallet_covers_full=True,
            is_dust_floored=False,
            offer_quick_fill_20=False,
        )

    dust_floor = _dust_threshold()
    _, order_amount = _compute_hybrid_shortfall_order_amount(
        total_price=clean_total,
        available_balance=clean_avail,
        use_quick_fill_20=False,
        already_covered_msg="",
    )
    return CheckoutAmountsPreview(
        total_price=clean_total,
        available_balance=clean_avail,
        shortfall=shortfall,
        order_amount=order_amount,
        remaining_after_purchase=Decimal("0.00"),
        wallet_covers_full=False,
        is_dust_floored=shortfall < dust_floor,
        offer_quick_fill_20=shortfall < Decimal("10.00"),
    )


def initiate_package_checkout(
    *,
    tenant: Tenant,
    student: "User",
    offer_id: int,
    use_quick_fill_20: bool = False,
    visitor_id: Optional[uuid.UUID] = None,
) -> "Order":
    """
    Validate offer access, wallet state, and shortfall, snapshot offer pricing,
    and create a PACKAGE_CHECKOUT top-up Order (superseding any unclaimed pending order).
    """
    from payments.models import Order
    from payments.services import create_topup_order

    if not tenant.payments_enabled:
        raise ValidationError("Payments are not enabled for this workspace.")

    offer = get_authorized_package_offer(
        tenant=tenant,
        student=student,
        offer_id=offer_id,
    )
    resolved = resolve_offer_price(offer)

    wallet = get_or_create_wallet(
        tenant=tenant,
        user=student,
        currency=tenant.default_currency,
    )
    if wallet.is_frozen:
        raise WalletFrozenError(
            "Your wallet is currently frozen; package checkout is paused."
        )

    available_balance = wallet.available_balance
    shortfall, order_amount = _compute_hybrid_shortfall_order_amount(
        total_price=resolved.total_price,
        available_balance=available_balance,
        use_quick_fill_20=use_quick_fill_20,
        already_covered_msg=(
            "Your available wallet balance already covers this package. "
            "Complete the purchase directly from your wallet."
        ),
    )

    snapshot = build_checkout_snapshot(
        offer=offer,
        resolved=resolved,
        currency=tenant.default_currency,
        prior_available_balance=available_balance,
        expected_shortfall=shortfall,
    )
    return create_topup_order(
        tenant=tenant,
        student=student,
        amount=order_amount,
        currency=tenant.default_currency,
        order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
        target_offer=offer,
        locked_checkout_snapshot=snapshot,
        visitor_id=visitor_id,
    )


@dataclass(frozen=True)
class SingleLessonCheckoutSpec:
    option: str
    title: str
    duration_minutes: int
    lesson_price: Decimal


def resolve_single_lesson_checkout_spec(
    *,
    teacher: "TeacherProfile",
    student: "User",
    target_lesson_option: str,
    free_trial_message: str = "Paid trial checkout requires a positive trial price.",
) -> SingleLessonCheckoutSpec:
    """Validate and resolve pricing and metadata for a SINGLE_LESSON_TOPUP option."""
    from booking.services import is_trial_eligible
    from payments.models import Order

    option = (target_lesson_option or "").strip()
    if option not in Order.ALLOWED_SINGLE_LESSON_OPTIONS:
        raise ValidationError("Invalid single-lesson checkout option.")

    if option == "trial":
        if not teacher.offers_trial:
            raise ValidationError(
                "This teacher does not currently offer trial lessons."
            )
        if teacher.trial_price is None or teacher.trial_price <= Decimal("0.00"):
            raise ValidationError(free_trial_message)
        if not is_trial_eligible(teacher, student):
            raise ValidationError("You are not eligible for a trial lesson.")
        return SingleLessonCheckoutSpec(
            option="trial",
            title="Trial Lesson (25 min)",
            duration_minutes=25,
            lesson_price=teacher.trial_price.quantize(Decimal("0.01")),
        )
    if option == "regular_25":
        if teacher.lesson_price_25 is None or teacher.lesson_price_25 <= Decimal(
            "0.00"
        ):
            raise ValidationError("25-minute lesson rate is not configured.")
        return SingleLessonCheckoutSpec(
            option="regular_25",
            title="1 Lesson (25 min)",
            duration_minutes=25,
            lesson_price=teacher.lesson_price_25.quantize(Decimal("0.01")),
        )

    if teacher.lesson_price is None or teacher.lesson_price <= Decimal("0.00"):
        raise ValidationError("50-minute lesson rate is not configured.")
    return SingleLessonCheckoutSpec(
        option="regular_50",
        title="1 Lesson (50 min)",
        duration_minutes=50,
        lesson_price=teacher.lesson_price.quantize(Decimal("0.01")),
    )


def initiate_single_lesson_checkout(
    *,
    tenant: Tenant,
    student: "User",
    target_lesson_option: str,
    use_quick_fill_20: bool = False,
    visitor_id: Optional[uuid.UUID] = None,
) -> "Order":
    """
    Validate single-lesson option (including trial eligibility), wallet state,
    and shortfall, and create a SINGLE_LESSON_TOPUP Order bypassing min_topup_amount.
    """
    from payments.models import Order
    from payments.services import create_topup_order

    if not tenant.payments_enabled:
        raise ValidationError("Payments are not enabled for this workspace.")

    spec = resolve_single_lesson_checkout_spec(
        teacher=tenant.teacher_profile,
        student=student,
        target_lesson_option=target_lesson_option,
    )
    option = spec.option
    lesson_price = spec.lesson_price
    duration_minutes = spec.duration_minutes

    wallet = get_or_create_wallet(
        tenant=tenant,
        user=student,
        currency=tenant.default_currency,
    )
    if wallet.is_frozen:
        raise WalletFrozenError(
            "Your wallet is currently frozen; single-lesson checkout is paused."
        )

    available_balance = wallet.available_balance
    shortfall, order_amount = _compute_hybrid_shortfall_order_amount(
        total_price=lesson_price,
        available_balance=available_balance,
        use_quick_fill_20=use_quick_fill_20,
        already_covered_msg=(
            "Your available wallet balance already covers this lesson. "
            "Proceed directly to booking."
        ),
    )

    snapshot = {
        "target_lesson_option": option,
        "duration_minutes": duration_minutes,
        "lesson_price": f"{lesson_price:.2f}",
        "currency": tenant.default_currency,
        "prior_available_balance": f"{available_balance:.2f}",
        "expected_shortfall": f"{shortfall:.2f}",
        "captured_at": timezone.now().isoformat(),
    }
    return create_topup_order(
        tenant=tenant,
        student=student,
        amount=order_amount,
        currency=tenant.default_currency,
        order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
        target_lesson_option=option,
        locked_checkout_snapshot=snapshot,
        visitor_id=visitor_id,
    )


@dataclass(frozen=True)
class PackageSpec:
    title: str
    lesson_format: str
    duration_minutes: int
    currency: str
    total_credits: int
    total_paid: Decimal
    regular_unit_price: Decimal
    validity_days: Optional[int]


@dataclass(frozen=True)
class PackageFulfillmentResult:
    outcome: str
    student_package: Optional[StudentPackage] = None
    fallback_reason: str = ""
    lock_entry: Optional[LedgerEntry] = None


def validate_manual_topup_offer_eligibility(
    *,
    tenant: Tenant,
    student: "User",
    target_offer: PackageOffer,
) -> ResolvedOfferPrice:
    """
    Validate tenant ownership, active status, PRIVATE student eligibility, and
    resolvable pricing for a teacher manual top-up target_offer.
    """
    if target_offer.tenant_id != tenant.id:
        raise ValidationError("Package offer does not belong to this workspace.")
    if not target_offer.is_active:
        raise ValidationError("Selected package offer is no longer active.")
    if (
        target_offer.visibility == PackageOffer.Visibility.PRIVATE
        and not target_offer.eligible_students.filter(pk=student.pk).exists()
    ):
        raise ValidationError(
            "Selected private package offer is not available for this student."
        )
    return resolve_offer_price(target_offer)


def list_resolvable_manual_topup_offers(
    tenant: Optional[Tenant],
) -> list[tuple[PackageOffer, ResolvedOfferPrice]]:
    """Return active tenant offers paired with resolved prices, skipping unpriced rates."""
    if tenant is None:
        return []
    offers = PackageOffer.objects.filter(tenant=tenant, is_active=True).order_by(
        "visibility", "duration_minutes", "lesson_count", "title"
    )
    resolved_offers: list[tuple[PackageOffer, ResolvedOfferPrice]] = []
    for offer in offers:
        try:
            resolved = resolve_offer_price(offer)
        except ValidationError:
            continue
        resolved_offers.append((offer, resolved))
    return resolved_offers


def _spec_from_offer(
    offer: PackageOffer,
    *,
    currency: str,
    resolved: ResolvedOfferPrice,
) -> PackageSpec:
    return PackageSpec(
        title=offer.title,
        lesson_format=offer.lesson_format,
        duration_minutes=offer.duration_minutes,
        currency=currency,
        total_credits=offer.lesson_count,
        total_paid=resolved.total_price,
        regular_unit_price=resolved.regular_unit_price,
        validity_days=offer.validity_days,
    )


def _mint_student_package_and_lock(
    *,
    tenant: Tenant,
    student: "User",
    locked_wallet: Wallet,
    source_offer: PackageOffer,
    source_order: Optional["Order"],
    spec: PackageSpec,
    now: datetime,
) -> tuple[StudentPackage, LedgerEntry]:
    """
    Create a StudentPackage and lock its funds from locked_wallet.available_balance
    into locked_wallet.package_balance via PACKAGE_LOCK under an active Wallet lock.
    """
    expires_at = (
        now + timedelta(days=int(spec.validity_days))
        if spec.validity_days is not None
        else None
    )
    student_pkg = StudentPackage.objects.create(
        tenant=tenant,
        student=student,
        teacher=source_offer.teacher,
        source_offer=source_offer,
        source_order=source_order,
        title=spec.title[:120],
        lesson_format=spec.lesson_format,
        duration_minutes=spec.duration_minutes,
        currency=spec.currency,
        total_credits=spec.total_credits,
        total_paid=spec.total_paid,
        regular_unit_price_snapshot=spec.regular_unit_price,
        status=StudentPackage.Status.ACTIVE,
        expires_at=expires_at,
    )
    lock_entry = lock_package_funds(
        locked_wallet,
        spec.total_paid,
        idempotency_key=f"tenant:{tenant.id}:package:{student_pkg.id}:lock",
        description=(
            f"Package purchase: {student_pkg.title} "
            f"({spec.total_credits}x{spec.duration_minutes}m)"
        ),
        metadata={
            "package_id": student_pkg.id,
            "reference_id": f"package_{student_pkg.id}",
        },
        emit_ws_event=True,
    )
    return student_pkg, lock_entry


def purchase_package_from_wallet(
    *,
    tenant: Tenant,
    student: "User",
    offer_id: int,
) -> StudentPackage:
    """
    Purchase an authorized PackageOffer directly from Wallet.available_balance
    under Wallet -> (create StudentPackage) lock ordering.
    """
    if not tenant.payments_enabled:
        raise ValidationError("Payments are not enabled for this workspace.")

    authorized_offer = get_authorized_package_offer(
        tenant=tenant,
        student=student,
        offer_id=offer_id,
    )
    resolved = resolve_offer_price(authorized_offer)
    spec = _spec_from_offer(
        authorized_offer,
        currency=tenant.default_currency,
        resolved=resolved,
    )

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=student,
            currency=tenant.default_currency,
        )
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet.pk)

        if locked_wallet.is_frozen:
            raise WalletFrozenError(
                f"Wallet {locked_wallet.pk} is frozen; cannot purchase packages."
            )
        if locked_wallet.available_balance < spec.total_paid:
            raise InsufficientBalanceError(
                f"Insufficient available balance: required {spec.total_paid}, "
                f"available {locked_wallet.available_balance}."
            )

        now = timezone.now()
        student_pkg, _ = _mint_student_package_and_lock(
            tenant=tenant,
            student=student,
            locked_wallet=locked_wallet,
            source_offer=authorized_offer,
            source_order=None,
            spec=spec,
            now=now,
        )

        create_and_send_notification(
            recipient=student,
            event_type=Notification.EventType.PACKAGE_ACTIVATED,
            level=Notification.Level.SUCCESS,
            title="Package Activated",
            message=(
                f"Your {student_pkg.title} package "
                f"({student_pkg.total_credits} lessons) is now active."
            ),
            action_url=reverse("booking:student_booking"),
            metadata={
                "student_package_id": student_pkg.id,
                "offer_id": authorized_offer.id,
                "dedup_key": f"package_activated:{student_pkg.id}",
            },
        )
        return student_pkg


def _extract_order_package_spec(locked_order: "Order") -> PackageSpec:
    snapshot = locked_order.locked_checkout_snapshot or {}
    offer = locked_order.target_offer
    if "total_price" in snapshot and "lesson_count" in snapshot:
        raw_validity = snapshot.get("validity_days")
        return PackageSpec(
            title=str(snapshot.get("title") or offer.title),
            lesson_format=str(snapshot.get("lesson_format") or offer.lesson_format),
            duration_minutes=int(
                snapshot.get("duration_minutes") or offer.duration_minutes
            ),
            currency=str(snapshot.get("currency") or locked_order.currency),
            total_credits=int(snapshot["lesson_count"]),
            total_paid=Decimal(str(snapshot["total_price"])).quantize(Decimal("0.01")),
            regular_unit_price=Decimal(str(snapshot["regular_unit_price"])).quantize(
                Decimal("0.01")
            ),
            validity_days=int(raw_validity) if raw_validity is not None else None,
        )

    resolved = resolve_offer_price(offer)
    return _spec_from_offer(
        offer,
        currency=locked_order.currency,
        resolved=resolved,
    )


def fulfill_package_order(
    *,
    locked_order: Optional["Order"],
    locked_payment: "Payment",
    locked_wallet: Wallet,
    now: Optional[datetime] = None,
    target_offer: Optional[PackageOffer] = None,
) -> PackageFulfillmentResult:
    """
    Atomically fulfill a PACKAGE_CHECKOUT Order (minting strictly from
    Order.locked_checkout_snapshot) or a teacher Manual Top-Up target_offer
    under already-acquired Order -> Payment -> Wallet locks.

    Never raises for async fallback conditions (late order past grace, frozen
    wallet, insufficient available_balance, or already-fulfilled order); instead
    returns PackageFulfillmentResult(outcome="package_fallback") so confirmed
    deposits stay safely in Wallet.available_balance.
    """
    current_time = now or timezone.now()

    if locked_order is not None and (
        locked_order.order_purpose == locked_order.Purpose.PACKAGE_CHECKOUT
    ):
        existing_pkg = StudentPackage.objects.filter(source_order=locked_order).first()
        if existing_pkg is not None:
            return PackageFulfillmentResult(
                outcome="package_fallback",
                student_package=existing_pkg,
                fallback_reason="order_already_fulfilled",
            )

        if locked_order.target_offer_id is None:
            return PackageFulfillmentResult(
                outcome="package_fallback",
                fallback_reason="missing_target_offer",
            )

        grace_hours = int(getattr(settings, "ORDER_GRACE_HOURS", 24))
        deadline = locked_order.expires_at + timedelta(hours=grace_hours)
        if current_time > deadline:
            return PackageFulfillmentResult(
                outcome="package_fallback",
                fallback_reason="order_grace_expired",
            )

        if locked_wallet.is_frozen:
            return PackageFulfillmentResult(
                outcome="package_fallback",
                fallback_reason="wallet_frozen",
            )

        spec = _extract_order_package_spec(locked_order)
        if locked_wallet.available_balance < spec.total_paid:
            return PackageFulfillmentResult(
                outcome="package_fallback",
                fallback_reason="insufficient_balance",
            )

        try:
            with transaction.atomic():
                student_pkg, lock_entry = _mint_student_package_and_lock(
                    tenant=locked_payment.tenant,
                    student=locked_order.student,
                    locked_wallet=locked_wallet,
                    source_offer=locked_order.target_offer,
                    source_order=locked_order,
                    spec=spec,
                    now=current_time,
                )
        except IntegrityError:
            existing_pkg = StudentPackage.objects.filter(
                source_order=locked_order
            ).first()
            if existing_pkg is not None:
                return PackageFulfillmentResult(
                    outcome="package_fallback",
                    student_package=existing_pkg,
                    fallback_reason="order_already_fulfilled",
                )
            raise

        return PackageFulfillmentResult(
            outcome="package_activated",
            student_package=student_pkg,
            lock_entry=lock_entry,
        )

    if target_offer is not None:
        resolved = resolve_offer_price(target_offer)
        spec = _spec_from_offer(
            target_offer,
            currency=locked_wallet.currency,
            resolved=resolved,
        )
        if locked_wallet.is_frozen:
            raise WalletFrozenError(
                f"Wallet {locked_wallet.pk} is frozen; cannot fulfill package."
            )
        if locked_wallet.available_balance < spec.total_paid:
            raise ValidationError(
                f"Combined balance (${locked_wallet.available_balance:.2f}) "
                f"is less than the package total (${spec.total_paid:.2f})."
            )
        student_pkg, lock_entry = _mint_student_package_and_lock(
            tenant=locked_payment.tenant,
            student=locked_wallet.user,
            locked_wallet=locked_wallet,
            source_offer=target_offer,
            source_order=None,
            spec=spec,
            now=current_time,
        )
        return PackageFulfillmentResult(
            outcome="package_activated",
            student_package=student_pkg,
            lock_entry=lock_entry,
        )

    return PackageFulfillmentResult(
        outcome="package_fallback",
        fallback_reason="no_package_target",
    )


@dataclass(frozen=True)
class PackageCancellationPreview:
    remaining_value: Decimal
    used_at_regular: Decimal
    refund_amount: Decimal
    clawback_amount: Decimal
    can_cancel: bool
    block_reason: str


def _compute_clawback_amounts(
    package: StudentPackage,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    remaining_value = package.remaining_value
    used_at_regular = (
        Decimal(package.used_credits) * package.regular_unit_price_snapshot
    ).quantize(Decimal("0.01"))
    refund_amount = max(Decimal("0.00"), package.total_paid - used_at_regular)
    refund_amount = min(refund_amount, remaining_value).quantize(Decimal("0.01"))
    clawback_amount = (remaining_value - refund_amount).quantize(Decimal("0.01"))
    return remaining_value, used_at_regular, refund_amount, clawback_amount


def preview_package_cancellation(
    package: StudentPackage,
    *,
    now: Optional[datetime] = None,
) -> PackageCancellationPreview:
    """
    Compute student cancellation eligibility, plain-language block reason (if any),
    and exact post-clawback refund and adjustment amounts for a StudentPackage.
    """
    current_time = now or timezone.now()
    remaining_value, used_at_regular, refund_amount, clawback_amount = (
        _compute_clawback_amounts(package)
    )

    block_reason = ""
    if package.status != StudentPackage.Status.ACTIVE:
        if package.status == StudentPackage.Status.EXHAUSTED:
            block_reason = "All lesson credits in this package have already been used."
        elif package.status == StudentPackage.Status.CANCELLED_REFUNDED:
            block_reason = "This package has already been cancelled."
        else:
            block_reason = "Expired packages cannot be cancelled for a refund."
    elif package.expires_at is not None and current_time >= package.expires_at:
        block_reason = "Expired packages and packages in a post-expiry grace period cannot be cancelled."
    elif package.reserved_credits != 0:
        block_reason = "Cancel or complete all upcoming booked lessons on this package before cancelling it."
    elif refund_amount <= Decimal("0.00"):
        block_reason = "Refund unavailable ($0.00): lessons already used equal or exceed the discounted amount paid."

    return PackageCancellationPreview(
        remaining_value=remaining_value,
        used_at_regular=used_at_regular,
        refund_amount=refund_amount,
        clawback_amount=clawback_amount,
        can_cancel=not bool(block_reason),
        block_reason=block_reason,
    )


@dataclass(frozen=True)
class PackageCancellationResult:
    student_package: StudentPackage
    refund_amount: Decimal
    clawback_amount: Decimal
    clawback_entry: Optional[LedgerEntry]
    release_entry: LedgerEntry


def cancel_student_package(
    *,
    tenant: Tenant,
    package: StudentPackage,
    student: "User",
    now: Optional[datetime] = None,
) -> PackageCancellationResult:
    """
    Cancel an active, unexpired StudentPackage with zero reserved bookings under
    Wallet -> StudentPackage lock, applying regular-rate discount clawback and
    releasing the positive net refund into Wallet.available_balance.
    """
    current_time = now or timezone.now()

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=student,
            currency=package.currency,
        )
        locked_wallet = Wallet.objects.select_for_update().get(
            pk=wallet.pk, tenant=tenant
        )
        locked_pkg = (
            StudentPackage.objects.select_for_update()
            .filter(pk=package.pk, tenant=tenant, student=student)
            .first()
        )
        if locked_pkg is None:
            raise StudentPackageNotFoundError("Lesson package not found.")

        if locked_pkg.status != StudentPackage.Status.ACTIVE:
            raise PackageCancellationError(
                "Only active lesson packages can be cancelled."
            )
        if locked_pkg.expires_at is not None and current_time >= locked_pkg.expires_at:
            raise PackageCancellationError(
                "Expired packages and packages in post-expiry grace cannot be cancelled."
            )
        if locked_pkg.reserved_credits != 0:
            raise PackageCancellationError(
                "Cancel or complete all open bookings on this package before cancelling it."
            )

        _, _, refund_amount, clawback_amount = _compute_clawback_amounts(locked_pkg)

        if refund_amount <= Decimal("0.00"):
            raise ZeroRefundCancellationError(
                "This package has $0.00 refundable balance after regular-rate usage calculation."
            )

        clawback_entry = None
        if clawback_amount > Decimal("0.00"):
            clawback_entry = consume_package_funds(
                locked_wallet,
                clawback_amount,
                idempotency_key=f"tenant:{tenant.id}:package:{locked_pkg.id}:clawback",
                description=f"Package discount clawback: {locked_pkg.title}",
                entry_type=LedgerEntry.EntryType.PACKAGE_CLAWBACK,
                metadata={
                    "package_id": locked_pkg.id,
                    "reference_id": f"package_{locked_pkg.id}",
                },
                emit_ws_event=False,
            )

        release_entry = release_package_funds(
            locked_wallet,
            refund_amount,
            idempotency_key=f"tenant:{tenant.id}:package:{locked_pkg.id}:release",
            description=f"Package cancellation refund: {locked_pkg.title}",
            metadata={
                "package_id": locked_pkg.id,
                "reference_id": f"package_{locked_pkg.id}",
            },
            emit_ws_event=True,
        )

        locked_pkg.clawback_consumed_amount = (
            locked_pkg.clawback_consumed_amount + clawback_amount
        ).quantize(Decimal("0.01"))
        locked_pkg.refunded_amount = (
            locked_pkg.refunded_amount + refund_amount
        ).quantize(Decimal("0.01"))
        locked_pkg.status = StudentPackage.Status.CANCELLED_REFUNDED
        locked_pkg.cancelled_at = current_time
        locked_pkg.save(
            update_fields=[
                "clawback_consumed_amount",
                "refunded_amount",
                "status",
                "cancelled_at",
                "updated_at",
            ]
        )

        package.clawback_consumed_amount = locked_pkg.clawback_consumed_amount
        package.refunded_amount = locked_pkg.refunded_amount
        package.status = locked_pkg.status
        package.cancelled_at = locked_pkg.cancelled_at
        package.updated_at = locked_pkg.updated_at

        return PackageCancellationResult(
            student_package=locked_pkg,
            refund_amount=refund_amount,
            clawback_amount=clawback_amount,
            clawback_entry=clawback_entry,
            release_entry=release_entry,
        )


def extend_package_expiry(
    *,
    tenant: Tenant,
    package: StudentPackage,
    actor: "User",
    new_expires_at: datetime,
    reason: str,
    now: Optional[datetime] = None,
) -> StudentPackageExpiryLog:
    """
    Extend a StudentPackage's expiration timestamp under Wallet -> StudentPackage lock,
    reactivating EXPIRED -> ACTIVE, resetting expiry_warning_sent_at, and writing
    an immutable StudentPackageExpiryLog audit entry.
    """
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError(
            "A non-empty reason is required to extend package expiry."
        )
    clean_reason = reason.strip()
    if len(clean_reason) > 255:
        raise ValidationError("Extension reason cannot exceed 255 characters.")
    if new_expires_at is None or timezone.is_naive(new_expires_at):
        raise ValidationError("new_expires_at must be a timezone-aware datetime.")

    current_time = now or timezone.now()

    with transaction.atomic():
        wallet = get_or_create_wallet(
            tenant=tenant,
            user=package.student,
            currency=package.currency,
        )
        Wallet.objects.select_for_update().get(pk=wallet.pk, tenant=tenant)

        locked_pkg = (
            StudentPackage.objects.select_for_update(of=("self",))
            .select_related("teacher")
            .filter(pk=package.pk, tenant=tenant)
            .first()
        )
        if locked_pkg is None:
            raise StudentPackageNotFoundError("Lesson package not found.")

        if actor is None or locked_pkg.teacher.user_id != actor.id:
            raise ValidationError(
                "Only the workspace teacher can extend package expiry."
            )

        if locked_pkg.status in (
            StudentPackage.Status.CANCELLED_REFUNDED,
            StudentPackage.Status.EXHAUSTED,
        ):
            raise ValidationError(
                "Cannot extend expiry for a cancelled or exhausted package."
            )
        if locked_pkg.forfeited_at is not None:
            raise ValidationError("Cannot extend expiry for a forfeited package.")
        if locked_pkg.expires_at is None:
            raise ValidationError(
                "Cannot extend expiry for a package that never expires."
            )

        min_allowed = max(current_time, locked_pkg.expires_at)
        if new_expires_at <= min_allowed:
            raise ValidationError(
                "New expiration date must be strictly later than both now and the current expiration date."
            )
        max_allowed = current_time + timedelta(days=365)
        if new_expires_at > max_allowed:
            raise ValidationError(
                "Package expiration cannot be extended more than 365 days from now."
            )

        previous_expires_at = locked_pkg.expires_at
        locked_pkg.expires_at = new_expires_at
        locked_pkg.expiry_warning_sent_at = None
        if (
            locked_pkg.grace_expires_at is not None
            and locked_pkg.grace_expires_at <= new_expires_at
        ):
            locked_pkg.grace_expires_at = None
        if locked_pkg.status == StudentPackage.Status.EXPIRED:
            locked_pkg.status = StudentPackage.Status.ACTIVE

        locked_pkg.save(
            update_fields=[
                "expires_at",
                "expiry_warning_sent_at",
                "grace_expires_at",
                "status",
                "updated_at",
            ]
        )

        log = StudentPackageExpiryLog.objects.create(
            package=locked_pkg,
            actor=actor,
            previous_expires_at=previous_expires_at,
            new_expires_at=new_expires_at,
            reason=clean_reason,
        )

        package.expires_at = locked_pkg.expires_at
        package.expiry_warning_sent_at = locked_pkg.expiry_warning_sent_at
        package.grace_expires_at = locked_pkg.grace_expires_at
        package.status = locked_pkg.status
        package.updated_at = locked_pkg.updated_at
        return log


def _format_percent_badge(percent: Decimal) -> str:
    if percent <= Decimal("0.00"):
        return ""
    formatted = f"{percent.quantize(Decimal('0.01')):.2f}".rstrip("0").rstrip(".")
    return f"{formatted}% OFF"


def _build_storefront_offer_card(
    offer: PackageOffer, teacher: "TeacherProfile"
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
        "is_featured": False,
    }


def _mark_featured_offer(cards: list[dict]) -> None:
    """Highlight the single best-value discounted package card in a tab."""
    discounted = [
        card
        for card in cards
        if card["discount_badge"] and card["regular_unit_price"] > card["unit_price"]
    ]
    if not discounted:
        return
    best = max(
        discounted,
        key=lambda c: (
            (c["regular_unit_price"] - c["unit_price"]) / c["regular_unit_price"],
            c["offer"].lesson_count,
        ),
    )
    best["is_featured"] = True


def build_payment_fallback_chat_url(
    user,
    teacher: Optional["TeacherProfile"],
) -> str:
    """Return a prefilled Conversation start URL for students needing alternative payment help."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    if (
        not user
        or not getattr(user, "is_authenticated", False)
        or getattr(user, "role", None) != User.Role.STUDENT
        or teacher is None
        or getattr(teacher, "user", None) is None
    ):
        return ""
    draft_message = (
        f"Hi {teacher.display_name}, I'd like to coordinate an alternative payment "
        "method for a lesson or wallet top-up."
    )
    start_url = reverse(
        "chat:start_conversation",
        kwargs={"username": teacher.user.username},
    )
    return f"{start_url}?{urlencode({'draft': draft_message})}"


def build_storefront_offer_context(
    request,
    *,
    teacher: Optional["TeacherProfile"],
    tenant: Optional[Tenant],
) -> dict:
    """Build shared storefront offers and checkout/terms/top-up modal context."""
    from django.contrib.auth import get_user_model

    from accounts.legal import (
        get_terms_gate_state,
        load_terms_markdown,
        render_terms_html,
    )
    from payments.services import (
        get_active_crypto_receiving_address,
        is_crypto_ingestion_enabled,
    )
    from wallet.services import get_student_wallet_snapshot

    User = get_user_model()
    payments_enabled = bool(tenant and tenant.payments_enabled)
    storefront_checkout_enabled = bool(
        payments_enabled and teacher and teacher.booking_complete
    )
    is_student = bool(
        request.user.is_authenticated and request.user.role == User.Role.STUDENT
    )

    offers_50: list[dict] = []
    offers_25: list[dict] = []
    private_offers: list[dict] = []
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
        _mark_featured_offer(offers_50)
        _mark_featured_offer(offers_25)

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
    checkout_context: dict = {}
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

    min_topup_amount = (
        tenant.min_topup_amount
        if tenant is not None
        else getattr(settings, "MIN_TOPUP_AMOUNT", Decimal("20.00"))
    )

    return {
        "payments_enabled": payments_enabled,
        "storefront_checkout_enabled": storefront_checkout_enabled,
        "is_student": is_student,
        "offers_50": offers_50,
        "offers_25": offers_25,
        "private_offers": private_offers,
        "auto_buy_offer_id": auto_buy_offer_id,
        "auto_buy_single": auto_buy_single,
        "min_topup_amount": min_topup_amount,
        "topup_min_amount": checkout_context.get("topup_min_amount", min_topup_amount),
        "dust_threshold": get_dust_threshold(),
        "payment_fallback_chat_url": build_payment_fallback_chat_url(
            request.user, teacher
        ),
        **checkout_context,
    }
