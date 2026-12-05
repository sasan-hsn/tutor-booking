from decimal import Decimal

from django.db import migrations

STANDARD_PACKAGE_TIERS = (
    {
        "title": "5-Lesson Pack (50 min)",
        "duration_minutes": 50,
        "lesson_count": 5,
        "discount_percent": Decimal("5.00"),
        "validity_days": 90,
        "sort_order": 10,
    },
    {
        "title": "10-Lesson Pack (50 min)",
        "duration_minutes": 50,
        "lesson_count": 10,
        "discount_percent": Decimal("10.00"),
        "validity_days": 180,
        "sort_order": 20,
    },
    {
        "title": "10-Lesson Pack (25 min)",
        "duration_minutes": 25,
        "lesson_count": 10,
        "discount_percent": Decimal("5.00"),
        "validity_days": 90,
        "sort_order": 30,
    },
    {
        "title": "20-Lesson Pack (25 min)",
        "duration_minutes": 25,
        "lesson_count": 20,
        "discount_percent": Decimal("10.00"),
        "validity_days": 180,
        "sort_order": 40,
    },
)


def seed_standard_package_offers(apps, schema_editor):
    TeacherProfile = apps.get_model("portfolio", "TeacherProfile")
    Tenant = apps.get_model("accounts", "Tenant")
    PackageOffer = apps.get_model("packages", "PackageOffer")

    for teacher in TeacherProfile.objects.all().iterator():
        tenant = Tenant.objects.filter(teacher_profile_id=teacher.pk).first()
        if tenant is None:
            continue
        for spec in STANDARD_PACKAGE_TIERS:
            PackageOffer.objects.get_or_create(
                tenant_id=tenant.pk,
                offer_kind="STANDARD",
                duration_minutes=spec["duration_minutes"],
                lesson_count=spec["lesson_count"],
                defaults={
                    "teacher_id": teacher.pk,
                    "title": spec["title"],
                    "lesson_format": "ONE_ON_ONE",
                    "pricing_mode": "DISCOUNT_PERCENT",
                    "discount_percent": spec["discount_percent"],
                    "validity_days": spec["validity_days"],
                    "visibility": "PUBLIC",
                    "is_active": True,
                    "sort_order": spec["sort_order"],
                },
            )


class Migration(migrations.Migration):
    dependencies = [
        ("packages", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(
            seed_standard_package_offers,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
