from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from payments.emails import build_dedup_key, send_dedup_multipart_email


def send_package_expiry_warning_email(
    package,
    *,
    now: datetime | None = None,
) -> bool:
    """
    Send a deduplicated upcoming-expiration reminder email to the package owner
    when active unused credits are within PACKAGE_EXPIRY_WARNING_DAYS of expiring.
    """
    student = package.student
    recipient_email = (getattr(student, "email", "") or "").strip()
    if not recipient_email or package.expires_at is None:
        return False

    current_time = now or timezone.now()
    remaining_seconds = max((package.expires_at - current_time).total_seconds(), 0)
    days_remaining = max(1, int((remaining_seconds + 86399) // 86400))

    student_tz = ZoneInfo(getattr(student, "timezone", "UTC") or "UTC")
    local_expiry = timezone.localtime(package.expires_at, student_tz)

    site_url = getattr(settings, "SITE_URL", "http://127.0.0.1:8000").rstrip("/")
    booking_url = f"{site_url}{reverse('booking:student_booking')}"
    site_name = getattr(settings, "SITE_NAME", "Tutor Booking")

    dedup_key = build_dedup_key(
        f"package_{package.id}",
        f"expiry_warning_{int(package.expires_at.timestamp())}",
    )

    return send_dedup_multipart_email(
        recipient_email=recipient_email,
        dedup_key=dedup_key,
        subject=f"Package Expiring Soon: {package.title} – {site_name}",
        text_template="packages/emails/package_expiry_warning.txt",
        html_template="packages/emails/package_expiry_warning.html",
        header_subtitle="Lesson Package Reminder",
        extra_context={
            "student_name": student.first_name or student.username,
            "package": package,
            "available_credits": package.available_credits,
            "days_remaining": days_remaining,
            "expires_at_display": local_expiry.strftime("%B %d, %Y at %H:%M"),
            "student_timezone": getattr(student, "timezone", "UTC") or "UTC",
            "booking_url": booking_url,
        },
    )
