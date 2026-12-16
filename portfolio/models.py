from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class TeacherProfile(models.Model):
    LESSON_DURATION_SHORT = 25
    LESSON_DURATION_STANDARD = 50
    TRIAL_DURATION = 25

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="teacher_profile",
    )
    bio = models.TextField(blank=True, default="")
    teaching_philosophy = models.TextField(blank=True, default="")

    class VideoAspect(models.TextChoices):
        AUTO = "auto", "Auto-detect (YouTube Shorts -> portrait)"
        LANDSCAPE = "landscape", "Landscape (16:9)"
        PORTRAIT = "portrait", "Portrait (9:16)"

    intro_video_url = models.URLField(max_length=500, blank=True, default="")
    intro_video_aspect = models.CharField(
        max_length=16,
        choices=VideoAspect.choices,
        default=VideoAspect.AUTO,
        db_default=VideoAspect.AUTO,
    )
    meeting_link = models.URLField(
        max_length=500,
        blank=True,
        default="",
        help_text="Your permanent video meeting link (e.g. Google Meet or Zoom) included in lesson confirmation and reminder emails.",
    )
    headline = models.CharField(max_length=255, blank=True, default="")
    lesson_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    lesson_price_25 = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    lesson_duration_minutes = models.PositiveSmallIntegerField(default=50)
    offers_trial = models.BooleanField(default=True)
    trial_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    trial_duration_minutes = models.PositiveSmallIntegerField(default=25)
    instant_tutoring_enabled = models.BooleanField(
        default=False,
        help_text="Allow students to book same-day lessons (subject to a 1-hour buffer).",
    )
    profile_picture = models.ImageField(
        upload_to="profile_pictures/", blank=True, null=True
    )
    hero_image = models.ImageField(upload_to="hero_images/", blank=True, null=True)
    contact_email = models.EmailField(blank=True, default="")
    whatsapp_number = models.CharField(max_length=20, blank=True, default="")
    telegram_username = models.CharField(max_length=64, blank=True, default="")
    instagram_username = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def display_name(self):
        return self.user.username.capitalize()

    @property
    def account_complete(self):
        return bool(self.user.first_name and self.user.last_name)

    @property
    def portfolio_complete(self):
        has_contact = bool(
            self.contact_email
            or self.whatsapp_number
            or self.telegram_username
            or self.instagram_username
        )
        return bool(
            self.headline
            and self.bio
            and self.teaching_philosophy
            and self.intro_video_url
            and self.hero_image
            and has_contact
        )

    @property
    def booking_complete(self):
        return bool(
            self.lesson_price
            and self.lesson_price > 0
            and self.lesson_price_25
            and self.lesson_price_25 > 0
        )

    def __str__(self):
        return f"Teacher Profile: {self.display_name}"


class Certificate(models.Model):
    teacher = models.ForeignKey(
        TeacherProfile,
        on_delete=models.CASCADE,
        related_name="certificates",
    )
    title = models.CharField(max_length=255)
    issued_by = models.CharField(max_length=255)
    issue_date = models.DateField(null=True, blank=True)
    certificate_number = models.CharField(max_length=100, blank=True, default="")
    credential_url = models.URLField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-issue_date", "-created_at"]

    def __str__(self):
        return f"{self.title} - {self.teacher.display_name}"
