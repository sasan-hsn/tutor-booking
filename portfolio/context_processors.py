import re

from portfolio.models import TeacherProfile


def global_teacher_context(request):
    """Make the primary teacher and derived contact links accessible across all templates."""
    teacher = TeacherProfile.objects.select_related("user").first()
    whatsapp_link = ""
    if teacher and teacher.whatsapp_number:
        digits = re.sub(r"\D", "", teacher.whatsapp_number)
        if digits:
            whatsapp_link = f"https://wa.me/{digits}"
    return {
        "default_teacher": teacher,
        "whatsapp_link": whatsapp_link,
    }
