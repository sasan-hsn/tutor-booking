import re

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
    """Make the primary teacher, brand title, contact links, and SEO defaults accessible across all templates."""
    teacher = TeacherProfile.objects.select_related("user").first()
    whatsapp_link = ""
    if teacher and teacher.whatsapp_number:
        digits = re.sub(r"\D", "", teacher.whatsapp_number)
        if digits:
            whatsapp_link = f"https://wa.me/{digits}"
    return {
        "default_teacher": teacher,
        "brand_title": _resolve_brand_title(teacher),
        "whatsapp_link": whatsapp_link,
        "canonical_url": build_canonical_url(request),
        "og_image_url": build_og_image_url(request, teacher=teacher),
        "default_seo_title": DEFAULT_SEO_TITLE,
        "default_seo_description": DEFAULT_SEO_DESCRIPTION,
    }
