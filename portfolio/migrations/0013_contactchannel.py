from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("portfolio", "0012_teacherprofile_intro_video_aspect"),
    ]

    operations = [
        migrations.CreateModel(
            name="ContactChannel",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "platform",
                    models.CharField(
                        choices=[
                            ("whatsapp", "WhatsApp"),
                            ("line", "LINE"),
                            ("wechat", "WeChat"),
                            ("zalo", "Zalo"),
                            ("telegram", "Telegram"),
                            ("instagram", "Instagram"),
                            ("kakaotalk", "KakaoTalk"),
                            ("other", "Other"),
                        ],
                        max_length=24,
                    ),
                ),
                (
                    "custom_label",
                    models.CharField(blank=True, default="", max_length=40),
                ),
                ("value", models.CharField(max_length=255)),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "teacher",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="contact_channels",
                        to="portfolio.teacherprofile",
                    ),
                ),
            ],
            options={
                "ordering": ["sort_order", "id"],
                "indexes": [
                    models.Index(
                        fields=["teacher", "sort_order"],
                        name="portfolio_cc_teacher_sort_idx",
                    ),
                ],
            },
        ),
    ]
