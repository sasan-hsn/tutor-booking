from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class PackageOffer(models.Model):
    class OfferKind(models.TextChoices):
        STANDARD = "STANDARD", "Standard"
        CUSTOM = "CUSTOM", "Custom"

    class LessonFormat(models.TextChoices):
        ONE_ON_ONE = "ONE_ON_ONE", "1-on-1"

    class PricingMode(models.TextChoices):
        DISCOUNT_PERCENT = "DISCOUNT_PERCENT", "Discount Percent"
        FIXED_PRICE = "FIXED_PRICE", "Fixed Total Price"

    class Visibility(models.TextChoices):
        PUBLIC = "PUBLIC", "Public"
        PRIVATE = "PRIVATE", "Private"

    DURATION_CHOICES = [
        (25, "25 min"),
        (50, "50 min"),
    ]

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="package_offers",
    )
    teacher = models.ForeignKey(
        "portfolio.TeacherProfile",
        on_delete=models.PROTECT,
        related_name="package_offers",
    )
    title = models.CharField(max_length=120)
    description = models.TextField(max_length=500, blank=True, default="")
    offer_kind = models.CharField(
        max_length=16,
        choices=OfferKind.choices,
        default=OfferKind.CUSTOM,
    )
    lesson_format = models.CharField(
        max_length=20,
        choices=LessonFormat.choices,
        default=LessonFormat.ONE_ON_ONE,
    )
    duration_minutes = models.PositiveSmallIntegerField(choices=DURATION_CHOICES)
    lesson_count = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(2), MaxValueValidator(100)],
    )
    pricing_mode = models.CharField(
        max_length=20,
        choices=PricingMode.choices,
        default=PricingMode.DISCOUNT_PERCENT,
    )
    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[
            MinValueValidator(Decimal("0.00")),
            MaxValueValidator(Decimal("90.00")),
        ],
    )
    fixed_total_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("1.00"))],
    )
    validity_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
    )
    visibility = models.CharField(
        max_length=16,
        choices=Visibility.choices,
        default=Visibility.PUBLIC,
    )
    eligible_students = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="private_package_offers",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=100)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "duration_minutes", "lesson_count", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "offer_kind", "duration_minutes", "lesson_count"],
                condition=models.Q(offer_kind="STANDARD"),
                name="unique_standard_package_offer_per_tenant",
            ),
            models.CheckConstraint(
                condition=models.Q(lesson_count__gte=2),
                name="package_offer_min_two_lessons",
            ),
            models.CheckConstraint(
                condition=models.Q(lesson_count__lte=100),
                name="package_offer_max_hundred_lessons",
            ),
            models.CheckConstraint(
                condition=models.Q(duration_minutes__in=[25, 50]),
                name="package_offer_valid_duration",
            ),
            models.CheckConstraint(
                condition=models.Q(discount_percent__isnull=True)
                | (
                    models.Q(discount_percent__gte=Decimal("0.00"))
                    & models.Q(discount_percent__lte=Decimal("90.00"))
                ),
                name="package_offer_discount_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(fixed_total_price__isnull=True)
                | models.Q(fixed_total_price__gte=Decimal("1.00")),
                name="package_offer_fixed_price_min_dollar",
            ),
            models.CheckConstraint(
                condition=models.Q(validity_days__isnull=True)
                | (models.Q(validity_days__gte=1) & models.Q(validity_days__lte=365)),
                name="package_offer_validity_bounds",
            ),
        ]

    def clean(self):
        super().clean()
        if (
            self.tenant_id
            and self.teacher_id
            and self.tenant.teacher_profile_id != self.teacher_id
        ):
            raise ValidationError("PackageOffer tenant must match the teacher profile.")

        if self.pricing_mode == self.PricingMode.DISCOUNT_PERCENT:
            if self.discount_percent is None:
                raise ValidationError(
                    {
                        "discount_percent": "Discount percent is required for percentage pricing."
                    }
                )
        elif self.pricing_mode == self.PricingMode.FIXED_PRICE:
            if self.fixed_total_price is None:
                raise ValidationError(
                    {
                        "fixed_total_price": "Fixed total price is required for fixed pricing."
                    }
                )

        if (
            self.is_active
            and self.teacher_id
            and self.duration_minutes in (25, 50)
            and self.lesson_count
        ):
            from packages.services import get_teacher_base_rate, resolve_offer_price

            base_rate = get_teacher_base_rate(self.teacher, self.duration_minutes)
            if base_rate is not None and base_rate > Decimal("0.00"):
                resolve_offer_price(self, teacher=self.teacher)

    def __str__(self):
        return (
            f"PackageOffer({self.title}, {self.offer_kind}, "
            f"{self.lesson_count}x{self.duration_minutes}m)"
        )


class StudentPackage(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        EXHAUSTED = "EXHAUSTED", "Exhausted"
        EXPIRED = "EXPIRED", "Expired"
        CANCELLED_REFUNDED = "CANCELLED_REFUNDED", "Cancelled & Refunded"

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="student_packages",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="student_packages",
    )
    teacher = models.ForeignKey(
        "portfolio.TeacherProfile",
        on_delete=models.PROTECT,
        related_name="student_packages",
    )
    source_offer = models.ForeignKey(
        PackageOffer,
        on_delete=models.PROTECT,
        related_name="purchased_packages",
    )
    source_order = models.ForeignKey(
        "payments.Order",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="purchased_packages",
    )

    # Immutable purchase snapshots
    title = models.CharField(max_length=120)
    lesson_format = models.CharField(
        max_length=20,
        choices=PackageOffer.LessonFormat.choices,
        default=PackageOffer.LessonFormat.ONE_ON_ONE,
    )
    duration_minutes = models.PositiveSmallIntegerField()
    currency = models.CharField(max_length=3, default="USD")
    total_credits = models.PositiveSmallIntegerField()
    total_paid = models.DecimalField(max_digits=12, decimal_places=2)
    regular_unit_price_snapshot = models.DecimalField(max_digits=10, decimal_places=2)

    # Tracked usage & financial counters
    used_credits = models.PositiveSmallIntegerField(default=0)
    reserved_credits = models.PositiveSmallIntegerField(default=0)
    recognized_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    reserved_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    clawback_consumed_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    refunded_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    forfeited_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
    )

    # Status & expiry lifecycle
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    purchased_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    grace_expires_at = models.DateTimeField(null=True, blank=True)
    student_grace_used = models.BooleanField(default=False)
    expiry_warning_sent_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    forfeited_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-purchased_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source_order"],
                condition=models.Q(source_order__isnull=False),
                name="unique_student_package_per_source_order",
            ),
            models.CheckConstraint(
                condition=models.Q(total_paid__gte=Decimal("1.00")),
                name="student_package_total_paid_min",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(used_credits__gte=0)
                    & models.Q(reserved_credits__gte=0)
                    & models.Q(used_credits__lte=models.F("total_credits"))
                    & models.Q(reserved_credits__lte=models.F("total_credits"))
                ),
                name="student_package_credit_bounds",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    used_credits__lte=models.F("total_credits")
                    - models.F("reserved_credits")
                ),
                name="student_package_used_plus_reserved_lte_total",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(recognized_amount__gte=Decimal("0.00"))
                    & models.Q(reserved_amount__gte=Decimal("0.00"))
                    & models.Q(clawback_consumed_amount__gte=Decimal("0.00"))
                    & models.Q(refunded_amount__gte=Decimal("0.00"))
                    & models.Q(forfeited_amount__gte=Decimal("0.00"))
                ),
                name="student_package_amounts_non_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    total_paid__gte=(
                        models.F("recognized_amount")
                        + models.F("reserved_amount")
                        + models.F("clawback_consumed_amount")
                        + models.F("refunded_amount")
                        + models.F("forfeited_amount")
                    )
                ),
                name="student_package_value_conservation",
            ),
        ]

    @property
    def available_credits(self) -> int:
        return self.total_credits - self.used_credits - self.reserved_credits

    @property
    def remaining_value(self) -> Decimal:
        return (
            self.total_paid
            - self.recognized_amount
            - self.clawback_consumed_amount
            - self.refunded_amount
            - self.forfeited_amount
        ).quantize(Decimal("0.01"))

    @property
    def effective_expires_at(self):
        if self.expires_at is None:
            return None
        if self.grace_expires_at is not None:
            return max(self.expires_at, self.grace_expires_at)
        return self.expires_at

    def __str__(self):
        return (
            f"StudentPackage({self.id}, student={self.student_id}, "
            f"{self.available_credits}/{self.total_credits}, {self.status})"
        )


class StudentPackageExpiryLog(models.Model):
    package = models.ForeignKey(
        StudentPackage,
        on_delete=models.PROTECT,
        related_name="expiry_logs",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="package_expiry_extensions",
    )
    previous_expires_at = models.DateTimeField(null=True, blank=True)
    new_expires_at = models.DateTimeField()
    reason = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return (
            f"StudentPackageExpiryLog({self.id}, package={self.package_id}, "
            f"new_expires_at={self.new_expires_at})"
        )
