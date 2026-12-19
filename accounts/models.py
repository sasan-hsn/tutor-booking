from decimal import Decimal
from zoneinfo import available_timezones

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower


def validate_timezone(value):
    if value not in available_timezones():
        raise ValidationError(f"{value} is not a valid timezone.")


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        email = email or ""
        return email.strip().lower()


class User(AbstractUser):
    class Role(models.TextChoices):
        TEACHER = "teacher", "Teacher"
        STUDENT = "student", "Student"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STUDENT)
    timezone = models.CharField(
        max_length=64, default="UTC", validators=[validate_timezone]
    )
    is_email_verified = models.BooleanField(default=False)
    pending_email = models.EmailField(blank=True, null=True)

    objects = UserManager()

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                name="unique_lower_email",
                condition=~models.Q(email=""),
            ),
        ]

    def clean(self):
        super().clean()
        if self.email and self.email.strip():
            self.email = self.email.strip().lower()
        else:
            self.email = ""
        if self.pending_email and self.pending_email.strip():
            self.pending_email = self.pending_email.strip().lower()
        else:
            self.pending_email = None

    def save(self, *args, **kwargs):
        if self.email and self.email.strip():
            self.email = self.email.strip().lower()
        else:
            self.email = ""
        if self.pending_email and self.pending_email.strip():
            self.pending_email = self.pending_email.strip().lower()
        else:
            self.pending_email = None
        super().save(*args, **kwargs)

    def __str__(self):
        return self.get_full_name() or self.username


class StudentProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="student_profile",
    )
    profile_picture = models.ImageField(
        upload_to="profile_pictures/", blank=True, null=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Student Profile: {self.user.username}"


def get_default_min_topup_amount():
    return getattr(settings, "MIN_TOPUP_AMOUNT", Decimal("20.00"))


class Tenant(models.Model):
    teacher_profile = models.OneToOneField(
        "portfolio.TeacherProfile",
        on_delete=models.PROTECT,
        related_name="tenant",
    )
    name = models.CharField(max_length=255)
    payments_enabled = models.BooleanField(default=False)
    default_currency = models.CharField(max_length=3, default="USD")
    min_topup_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=get_default_min_topup_amount,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Tenant: {self.name} ({self.default_currency})"


class TermsAcceptance(models.Model):
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="terms_acceptances",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="terms_acceptances",
    )
    version = models.CharField(max_length=16)
    ip_address = models.GenericIPAddressField()
    user_agent = models.TextField(blank=True, default="")
    accepted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "tenant", "version"],
                name="unique_user_tenant_terms_version",
            ),
        ]

    def __str__(self):
        return f"TermsAcceptance: {self.user} - v{self.version} ({self.tenant})"


class SocialAccount(models.Model):
    class Provider(models.TextChoices):
        GOOGLE = "google", "Google"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="social_accounts",
    )
    provider = models.CharField(max_length=32, choices=Provider.choices)
    provider_subject = models.CharField(max_length=255)
    email_at_link = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    last_login_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "provider_subject"],
                name="unique_social_provider_subject",
            ),
            models.UniqueConstraint(
                fields=["user", "provider"],
                name="unique_user_social_provider",
            ),
        ]

    def clean(self):
        super().clean()
        if self.email_at_link and self.email_at_link.strip():
            self.email_at_link = self.email_at_link.strip().lower()
        else:
            self.email_at_link = ""

    def save(self, *args, **kwargs):
        if self.email_at_link and self.email_at_link.strip():
            self.email_at_link = self.email_at_link.strip().lower()
        else:
            self.email_at_link = ""
        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"{self.get_provider_display()} ({self.provider_subject}) -> {self.user_id}"
        )
