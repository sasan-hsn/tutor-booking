from django.utils.functional import SimpleLazyObject

from chat.models import GuestInquiry
from chat.services import build_guest_inquiry_timing_token
from portfolio.contacts import resolve_contact_channel
from portfolio.models import TeacherProfile
from portfolio.seo import (
    build_canonical_url,
    build_og_image_url,
    get_default_seo_description,
    get_default_seo_title,
    get_default_site_name,
)


def resolve_brand_title(teacher) -> str:
    """Compute the public/dashboard brand title from the resolved teacher without extra queries."""
    if teacher is None:
        return "Tutor Booking"
    name = (teacher.display_name or "").strip()
    if not name and getattr(teacher, "user_id", None):
        name = (teacher.user.first_name or "").strip()
    return f"English by {name}" if name else "Tutor Booking"


_resolve_brand_title = resolve_brand_title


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

    default_site_name = get_default_site_name()

    return {
        "default_teacher": teacher,
        "brand_title": resolve_brand_title(teacher),
        "default_site_name": default_site_name,
        "contact_channels": contact_channels,
        "guest_inquiry_topics": GuestInquiry.Topic.choices,
        "guest_inquiry_timing_token": SimpleLazyObject(
            build_guest_inquiry_timing_token
        ),
        "canonical_url": build_canonical_url(request),
        "og_image_url": build_og_image_url(request, teacher=teacher),
        "default_seo_title": get_default_seo_title(default_site_name),
        "default_seo_description": get_default_seo_description(default_site_name),
    }
