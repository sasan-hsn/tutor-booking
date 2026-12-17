from django.db import migrations


def _clean_legacy_value(platform: str, raw_value: str) -> str:
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if platform == "whatsapp":
        if lowered.startswith("http://wa.me/"):
            return "https://wa.me/" + cleaned[len("http://wa.me/") :]
        return cleaned
    if platform == "telegram":
        if lowered.startswith("http://t.me/"):
            return "https://t.me/" + cleaned[len("http://t.me/") :]
        if lowered.startswith("http://telegram.me/"):
            return "https://telegram.me/" + cleaned[len("http://telegram.me/") :]
        if lowered.startswith("https://"):
            return cleaned
        return cleaned.lstrip("@").strip()
    if platform == "instagram":
        if lowered.startswith("http://instagram.com/"):
            return "https://instagram.com/" + cleaned[len("http://instagram.com/") :]
        if lowered.startswith("http://www.instagram.com/"):
            return (
                "https://www.instagram.com/"
                + cleaned[len("http://www.instagram.com/") :]
            )
        if lowered.startswith("https://"):
            return cleaned
        return cleaned.lstrip("@").strip()
    return cleaned


def migrate_legacy_contact_channels(apps, schema_editor):
    TeacherProfile = apps.get_model("portfolio", "TeacherProfile")
    ContactChannel = apps.get_model("portfolio", "ContactChannel")

    for teacher in TeacherProfile.objects.order_by("id"):
        existing_orders = list(
            ContactChannel.objects.filter(teacher_id=teacher.id).values_list(
                "sort_order", flat=True
            )
        )
        next_order = (max(existing_orders) + 1) if existing_orders else 0
        legacy_pairs = [
            ("whatsapp", teacher.whatsapp_number),
            ("telegram", teacher.telegram_username),
            ("instagram", teacher.instagram_username),
        ]
        for platform, raw_value in legacy_pairs:
            if next_order >= 6:
                break
            cleaned = _clean_legacy_value(platform, raw_value)
            if not cleaned:
                continue
            ContactChannel.objects.create(
                teacher_id=teacher.id,
                platform=platform,
                custom_label="",
                value=cleaned[:255],
                sort_order=next_order,
            )
            next_order += 1


def _extract_legacy_handle(platform: str, value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if platform == "whatsapp":
        for prefix in ("https://wa.me/", "http://wa.me/"):
            if lowered.startswith(prefix):
                return cleaned[len(prefix) :].strip("/")[:20]
        return cleaned[:20]
    if platform == "telegram":
        for prefix in (
            "https://t.me/",
            "http://t.me/",
            "https://telegram.me/",
            "http://telegram.me/",
        ):
            if lowered.startswith(prefix):
                return cleaned[len(prefix) :].strip("/").lstrip("@")[:64]
        return cleaned.lstrip("@")[:64]
    if platform == "instagram":
        for prefix in (
            "https://instagram.com/",
            "http://instagram.com/",
            "https://www.instagram.com/",
            "http://www.instagram.com/",
        ):
            if lowered.startswith(prefix):
                return cleaned[len(prefix) :].strip("/").lstrip("@")[:64]
        return cleaned.lstrip("@")[:64]
    return ""


def restore_legacy_contact_channels(apps, schema_editor):
    TeacherProfile = apps.get_model("portfolio", "TeacherProfile")
    ContactChannel = apps.get_model("portfolio", "ContactChannel")

    for teacher in TeacherProfile.objects.order_by("id"):
        channels = list(
            ContactChannel.objects.filter(teacher_id=teacher.id).order_by(
                "sort_order", "id"
            )
        )
        restored = {}
        for channel in channels:
            if channel.platform in ("whatsapp", "telegram", "instagram"):
                restored.setdefault(
                    channel.platform,
                    _extract_legacy_handle(channel.platform, channel.value),
                )
        teacher.whatsapp_number = restored.get("whatsapp", "")
        teacher.telegram_username = restored.get("telegram", "")
        teacher.instagram_username = restored.get("instagram", "")
        teacher.save(
            update_fields=[
                "whatsapp_number",
                "telegram_username",
                "instagram_username",
            ]
        )

    ContactChannel.objects.filter(
        platform__in=["whatsapp", "telegram", "instagram"]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("portfolio", "0013_contactchannel"),
    ]

    operations = [
        migrations.RunPython(
            migrate_legacy_contact_channels,
            reverse_code=restore_legacy_contact_channels,
        ),
    ]
