from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone


class RegularAvailability(models.Model):
    class DayOfWeek(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    teacher = models.ForeignKey(
        "portfolio.TeacherProfile",
        on_delete=models.CASCADE,
        related_name="regular_availabilities",
    )
    day_of_week = models.PositiveSmallIntegerField(choices=DayOfWeek.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()

    class Meta:
        ordering = ["day_of_week", "start_time"]

    def clean(self):
        super().clean()

        if (
            self.teacher_id
            and hasattr(self.teacher, "user")
            and not self.teacher.user.is_email_verified
        ):
            raise ValidationError(
                "You must verify your email address before setting availability."
            )

        if self.start_time and self.end_time and self.start_time >= self.end_time:
            raise ValidationError({"end_time": "End time must be after start time."})

        overlapping = RegularAvailability.objects.filter(
            teacher=self.teacher,
            day_of_week=self.day_of_week,
            start_time__lt=self.end_time,
            end_time__gt=self.start_time,
        )

        if self.pk:
            overlapping = overlapping.exclude(pk=self.pk)

        if overlapping.exists():
            raise ValidationError(
                "This time slot overlaps with an existing availability."
            )

    def __str__(self):
        return f"{self.get_day_of_week_display()}: {self.start_time} - {self.end_time}"


class WeeklyOverride(models.Model):
    teacher = models.ForeignKey(
        "portfolio.TeacherProfile",
        on_delete=models.CASCADE,
        related_name="weekly_overrides",
    )
    date = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    is_available = models.BooleanField(default=True)

    class Meta:
        ordering = ["date", "start_time"]

    def clean(self):
        super().clean()

        if (
            self.teacher_id
            and hasattr(self.teacher, "user")
            and not self.teacher.user.is_email_verified
        ):
            raise ValidationError(
                "You must verify your email address before setting availability."
            )

        # Case 1: Full-day off override (is_available = False)
        if not self.is_available:
            if self.start_time or self.end_time:
                raise ValidationError(
                    "Start and end times must be empty when marking a day as full-day off."
                )

            existing_overrides = WeeklyOverride.objects.filter(
                teacher=self.teacher, date=self.date
            )
            if self.pk:
                existing_overrides = existing_overrides.exclude(pk=self.pk)

            if existing_overrides.exists():
                raise ValidationError("An override entry already exists for this date.")

        # Case 2: Active availability slot (is_available = True)
        else:
            if not self.start_time or not self.end_time:
                raise ValidationError(
                    {
                        "start_time": "Start and end times are required for active availability slots."
                    }
                )

            if self.start_time >= self.end_time:
                raise ValidationError(
                    {"end_time": "End time must be after start time."}
                )

            off_override = WeeklyOverride.objects.filter(
                teacher=self.teacher, date=self.date, is_available=False
            )
            if self.pk:
                off_override = off_override.exclude(pk=self.pk)

            if off_override.exists():
                raise ValidationError(
                    "This date is already marked as full-day off. Remove that entry first."
                )

            overlapping_qs = WeeklyOverride.objects.filter(
                teacher=self.teacher,
                date=self.date,
                is_available=True,
                start_time__lt=self.end_time,
                end_time__gt=self.start_time,
            )
            if self.pk:
                overlapping_qs = overlapping_qs.exclude(pk=self.pk)

            if overlapping_qs.exists():
                raise ValidationError(
                    "This time slot overlaps with another active availability slot on the same date."
                )

    def __str__(self):
        status = "Available" if self.is_available else "Unavailable"
        return (
            f"{self.date} ({status}): {self.start_time or ''} - {self.end_time or ''}"
        )


class BookingQuerySet(models.QuerySet):
    def delete(self):
        with transaction.atomic():
            if self.filter(payment_status=Booking.PaymentStatus.RESERVED).exists():
                raise ValidationError(Booking.ACTIVE_HOLD_DELETE_ERROR)
            return super().delete()


class Booking(models.Model):
    ACTIVE_HOLD_DELETE_ERROR = "Cannot delete booking with active funds hold"

    class LessonType(models.TextChoices):
        TRIAL = "trial", "Trial Lesson"
        REGULAR = "regular", "Regular Lesson"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        DISPUTING = "disputing", "Disputing"
        RESOLVED = "resolved", "Resolved"
        EXPIRED = "expired", "Expired"

    class PaymentStatus(models.TextChoices):
        LEGACY_EXTERNAL = "LEGACY_EXTERNAL", "Legacy External"
        NOT_REQUIRED = "NOT_REQUIRED", "Not Required"
        UNPAID = "UNPAID", "Unpaid"
        RESERVED = "RESERVED", "Reserved"
        CONSUMED = "CONSUMED", "Consumed"
        RELEASED = "RELEASED", "Released"

    class SettlementReason(models.TextChoices):
        COMPLETED = "COMPLETED", "Completed"
        LATE_CANCEL = "LATE_CANCEL", "Late Cancel"
        STUDENT_ABSENT = "STUDENT_ABSENT", "Student Absent"
        NOT_HELD_TEACHER_FAULT = "NOT_HELD_TEACHER_FAULT", "Not Held (Teacher Fault)"
        STUDENT_CANCELLED = "STUDENT_CANCELLED", "Student Cancelled"
        TEACHER_CANCELLED = "TEACHER_CANCELLED", "Teacher Cancelled"
        TEACHER_DECLINED = "TEACHER_DECLINED", "Teacher Declined"
        EXPIRED_PENDING = "EXPIRED_PENDING", "Expired Pending"
        DISPUTE_STUDENT_FAVOR = "DISPUTE_STUDENT_FAVOR", "Dispute (Student Favor)"
        DISPUTE_TEACHER_FAVOR = "DISPUTE_TEACHER_FAVOR", "Dispute (Teacher Favor)"
        DISPUTE_EXPIRED = "DISPUTE_EXPIRED", "Dispute Expired"

    class DisputeResolution(models.TextChoices):
        STUDENT_FAVOR = "STUDENT_FAVOR", "Student Favor"
        TEACHER_FAVOR = "TEACHER_FAVOR", "Teacher Favor"
        EXPIRED_AUTO_STUDENT = "EXPIRED_AUTO_STUDENT", "Expired (Auto Student)"

    JOIN_WINDOW_PRE_START_MINUTES = 10
    JOIN_WINDOW_POST_END_MINUTES = 10

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bookings"
    )
    teacher = models.ForeignKey(
        "portfolio.TeacherProfile", on_delete=models.CASCADE, related_name="bookings"
    )
    student_package = models.ForeignKey(
        "packages.StudentPackage",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="bookings",
    )
    trial_claim = models.ForeignKey(
        "booking.TrialClaim",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bookings",
    )
    trial_claim_settled = models.BooleanField(default=False)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(
        default=50,
        validators=[MinValueValidator(1)],
    )
    lesson_type = models.CharField(
        max_length=10, choices=LessonType.choices, default=LessonType.REGULAR
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    cancellation_requested = models.BooleanField(default=False)
    completion_note = models.TextField(blank=True, null=True)
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.UNPAID,
    )
    held_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    settlement_reason = models.CharField(
        max_length=32,
        choices=SettlementReason.choices,
        blank=True,
        null=True,
    )
    dispute_opened_at = models.DateTimeField(null=True, blank=True)
    dispute_reason = models.TextField(blank=True, default="")
    dispute_resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="resolved_disputes",
    )
    dispute_resolution = models.CharField(max_length=32, blank=True, null=True)
    reminder_24h_sent = models.BooleanField(default=False, db_index=True)
    reminder_1h_sent = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = BookingQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Booking"
        verbose_name_plural = "Bookings"
        indexes = [
            models.Index(fields=["status", "start_at"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["teacher", "start_at"],
                condition=models.Q(status__in=["pending", "confirmed"]),
                name="unique_active_teacher_datetime_booking",
            )
        ]

    def _validate_post_cutover_payment_status(self):
        if self.teacher_id and self.payment_status == self.PaymentStatus.UNPAID:
            from accounts.models import Tenant

            if Tenant.objects.filter(
                teacher_profile_id=self.teacher_id,
                payments_enabled=True,
            ).exists():
                raise ValidationError(
                    {
                        "payment_status": (
                            "Cannot create an UNPAID booking when tenant payments "
                            "are enabled."
                        )
                    }
                )

    def clean(self):
        super().clean()

        self._validate_post_cutover_payment_status()

        if self.start_at and self.end_at and self.start_at >= self.end_at:
            raise ValidationError({"end_at": "End time must be after start time."})

        if self.duration_minutes is not None and self.duration_minutes <= 0:
            raise ValidationError(
                {"duration_minutes": "Duration must be greater than zero."}
            )

        if (
            self.teacher_id
            and self.student_id
            and self.teacher.user_id == self.student_id
        ):
            raise ValidationError(
                {"student": "A teacher cannot book their own availability."}
            )

        if self.teacher_id and self.start_at and self.end_at:
            overlapping = Booking.objects.filter(
                teacher=self.teacher,
                status__in=[self.Status.PENDING, self.Status.CONFIRMED],
                start_at__lt=self.end_at,
                end_at__gt=self.start_at,
            )
            if self.pk:
                overlapping = overlapping.exclude(pk=self.pk)

            if overlapping.exists():
                raise ValidationError(
                    "This time overlaps with another booking for this teacher."
                )

    def save(self, *args, **kwargs):
        self._validate_post_cutover_payment_status()
        self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.payment_status == self.PaymentStatus.RESERVED or (
            self.pk is not None
            and Booking.objects.filter(
                pk=self.pk, payment_status=self.PaymentStatus.RESERVED
            ).exists()
        ):
            raise ValidationError(self.ACTIVE_HOLD_DELETE_ERROR)
        return super().delete(*args, **kwargs)

    @property
    def student_display_name(self):
        return self.student.get_full_name() or self.student.username

    @property
    def teacher_display_name(self):
        return self.teacher.user.get_full_name() or self.teacher.user.username

    @property
    def student_display_user(self):
        return self.student

    @property
    def teacher_display_user(self):
        return self.teacher.user

    @property
    def join_window_starts_at(self):
        return self.start_at - timedelta(minutes=self.JOIN_WINDOW_PRE_START_MINUTES)

    @property
    def join_window_ends_at(self):
        return self.end_at + timedelta(minutes=self.JOIN_WINDOW_POST_END_MINUTES)

    @property
    def is_joinable(self):
        now = timezone.now()
        return (
            self.status == self.Status.CONFIRMED
            and self.join_window_starts_at <= now <= self.join_window_ends_at
        )

    @property
    def is_live(self):
        return (
            self.status == self.Status.CONFIRMED
            and self.start_at <= timezone.now() < self.end_at
        )

    @property
    def is_awaiting_resolution(self):
        if self.status != self.Status.CONFIRMED:
            return False
        now = timezone.now()
        if self.cancellation_requested and now >= self.start_at:
            return True
        return self.end_at < now

    @property
    def meeting_link(self):
        return self.teacher.meeting_link

    @property
    def student_local_start(self):
        return timezone.localtime(
            self.start_at, ZoneInfo(self.student.timezone)
        ).replace(tzinfo=None)

    @property
    def teacher_local_start(self):
        return timezone.localtime(
            self.start_at, ZoneInfo(self.teacher.user.timezone)
        ).replace(tzinfo=None)

    @property
    def student_local_end(self):
        return timezone.localtime(self.end_at, ZoneInfo(self.student.timezone)).replace(
            tzinfo=None
        )

    @property
    def teacher_local_end(self):
        return timezone.localtime(
            self.end_at, ZoneInfo(self.teacher.user.timezone)
        ).replace(tzinfo=None)

    @property
    def duration_display(self):
        return f"{self.duration_minutes} min"

    def __str__(self):
        return (
            f"Booking #{self.id} | {self.student} |"
            f" {self.get_lesson_type_display()} | {self.get_status_display()}"
        )


@receiver(pre_delete, sender=Booking)
def prevent_reserved_booking_cascade_delete(sender, instance, **kwargs):
    if instance.payment_status == Booking.PaymentStatus.RESERVED:
        raise ValidationError(Booking.ACTIVE_HOLD_DELETE_ERROR)


class Review(models.Model):
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews"
    )
    booking = models.OneToOneField(
        Booking, on_delete=models.CASCADE, related_name="review"
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    comment = models.TextField(blank=True, null=True)
    is_approved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Review"
        verbose_name_plural = "Reviews"

    def clean(self):
        super().clean()

        if hasattr(self, "booking") and self.booking:
            if self.booking.status != Booking.Status.COMPLETED:
                raise ValidationError("You can only review completed bookings.")

            if hasattr(self, "student") and self.student:
                if self.booking.student != self.student:
                    raise ValidationError("You can only review your own bookings.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def star_range(self):
        return [True] * self.rating + [False] * (5 - self.rating)

    def __str__(self):
        return f"Review for Booking #{self.booking.id} | Rating: {self.rating}"


class TeacherDailyDigestRecord(models.Model):
    class Status(models.TextChoices):
        SENT = "sent", "Sent"
        SKIPPED_EMPTY = "skipped_empty", "Skipped Empty"

    teacher = models.ForeignKey(
        "portfolio.TeacherProfile",
        on_delete=models.CASCADE,
        related_name="daily_digest_records",
    )
    target_date = models.DateField(
        help_text="The date of the schedule summarized in this digest (in teacher's timezone).",
    )
    booking_count = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.SENT,
    )
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-target_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["teacher", "target_date"],
                name="unique_teacher_daily_digest_target_date",
            )
        ]

    def __str__(self):
        return f"Daily Digest for {self.teacher} on {self.target_date} ({self.get_status_display()})"


class TrialClaim(models.Model):
    class Status(models.TextChoices):
        ACTIVE_HOLD = "ACTIVE_HOLD", "Active Hold"
        CONSUMED = "CONSUMED", "Consumed"
        RELEASED = "RELEASED", "Released"

    tenant = models.ForeignKey(
        "accounts.Tenant",
        on_delete=models.PROTECT,
        related_name="trial_claims",
    )
    canonical_email_hash = models.CharField(max_length=64, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE_HOLD,
    )
    timely_cancel_count = models.PositiveSmallIntegerField(default=0)
    first_claimed_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "canonical_email_hash"],
                name="unique_tenant_trial_claim_hash",
            ),
        ]

    def __str__(self):
        return f"TrialClaim #{self.id} | {self.tenant} | {self.status}"
