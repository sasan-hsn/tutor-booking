from django.utils.functional import SimpleLazyObject

from chat.models import GuestInquiry
from chat.services import build_guest_inquiry_timing_token
from portfolio.contacts import resolve_contact_channel
from portfolio.models import TeacherProfile
from portfolio.seo import (
    DEFAULT_SEO_DESCRIPTION,
    DEFAULT_SEO_TITLE,
    build_canonical_url,
    build_og_image_url,
)


def _resolve_brand_title(teacher) -> str:
    """Compute the public/dashboard brand title from the resolved teacher without extra queries."""
    if teacher is None:
        return "Tutor Booking"
    name = (teacher.display_name or "").strip()
    if not name and getattr(teacher, "user_id", None):
        name = (teacher.user.first_name or "").strip()
    return f"English with {name}" if name else "Tutor Booking"


def global_teacher_context(request):
    """Make the primary teacher, brand title, contact channels, and SEO defaults accessible across all templates."""
    teacher = TeacherProfile.objects.select_related("user").first()
    if teacher is None:
        contact_channels = []
    else:

        def _load_contact_channels():
            return [
                resolve_contact_channel(channel)
                for channel in teacher.contact_channels.order_by("sort_order", "id")
            ]

        contact_channels = SimpleLazyObject(_load_contact_channels)

    return {
        "default_teacher": teacher,
        "brand_title": _resolve_brand_title(teacher),
        "contact_channels": contact_channels,
        "guest_inquiry_topics": GuestInquiry.Topic.choices,
        "guest_inquiry_timing_token": SimpleLazyObject(
            build_guest_inquiry_timing_token
        ),
        "canonical_url": build_canonical_url(request),
        "og_image_url": build_og_image_url(request, teacher=teacher),
        "default_seo_title": DEFAULT_SEO_TITLE,
        "default_seo_description": DEFAULT_SEO_DESCRIPTION,
    }
