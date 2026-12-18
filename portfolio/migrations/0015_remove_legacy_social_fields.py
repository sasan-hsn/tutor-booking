from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("portfolio", "0014_migrate_legacy_contact_channels"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="teacherprofile",
            name="instagram_username",
        ),
        migrations.RemoveField(
            model_name="teacherprofile",
            name="telegram_username",
        ),
        migrations.RemoveField(
            model_name="teacherprofile",
            name="whatsapp_number",
        ),
    ]
