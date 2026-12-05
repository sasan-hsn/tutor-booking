from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from accounts.models import Tenant
from packages.models import PackageOffer

if TYPE_CHECKING:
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


def _dust_threshold() -> Decimal:
    return Decimal(str(getattr(settings, "DUST_THRESHOLD", Decimal("1.00")))).quantize(
        Decimal("0.01")
    )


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
