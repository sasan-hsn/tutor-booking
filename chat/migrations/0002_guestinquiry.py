from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0009_termsacceptance_user_agent"),
        ("chat", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="GuestInquiry",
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
                ("name", models.CharField(max_length=120)),
                ("contact", models.CharField(max_length=255)),
                (
                    "topic",
                    models.CharField(
                        choices=[
                            ("general", "General question"),
                            ("trial_lessons", "Trial or lesson schedule"),
                            ("alternative_payment", "Alternative payment"),
                            ("packages", "Lesson packages"),
                        ],
                        default="general",
                        max_length=40,
                    ),
                ),
                ("message", models.TextField(max_length=2000)),
                ("is_resolved", models.BooleanField(db_index=True, default=False)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "resolved_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="resolved_guest_inquiries",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="guest_inquiries",
                        to="accounts.tenant",
                    ),
                ),
            ],
            options={
                "ordering": ["is_resolved", "-created_at"],
                "indexes": [
                    models.Index(
                        fields=["tenant", "is_resolved", "-created_at"],
                        name="chat_gi_tenant_res_created_idx",
                    ),
                ],
            },
        ),
    ]
