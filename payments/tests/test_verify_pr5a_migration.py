import io
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from payments.models import PaymentAddress
from wallet.models import LedgerEntry, Wallet


class VerifyPr5aMigrationCommandTests(TestCase):
    def setUp(self):
        super().setUp()
        self.teacher_user = User.objects.create_user(
            username="pr5a_cmd_teacher",
            email="pr5a_cmd_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher_profile = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher_profile)
        self.student_user = User.objects.create_user(
            username="pr5a_cmd_student",
            email="pr5a_cmd_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_profile,
            start_at=now - timedelta(days=1),
            end_at=now - timedelta(days=1) + timedelta(minutes=50),
            status=Booking.Status.COMPLETED,
            price=Decimal("30.00"),
            payment_status=Booking.PaymentStatus.LEGACY_EXTERNAL,
        )
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_profile,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            status=Booking.Status.PENDING,
            price=Decimal("0.00"),
            payment_status=Booking.PaymentStatus.NOT_REQUIRED,
        )

    def test_clean_pr5a_state_passes_and_leaves_zero_probe_rows(self):
        out = io.StringIO()
        call_command("verify_pr5a_migration", stdout=out)
        output = out.getvalue()

        self.assertIn("PR 5A Migration Verification", output)
        self.assertIn("All migrations applied", output)
        self.assertIn("trg_immutable_ledger_entry", output)
        self.assertIn("models.PROTECT", output)
        self.assertIn("PaymentAddress count: 0", output)
        self.assertIn("PASSED", output)
        # Ensure trigger probe rolled back cleanly with zero leftover rows
        self.assertEqual(LedgerEntry.objects.count(), 0)
        self.assertEqual(Wallet.objects.count(), 0)

    def test_fails_when_payment_address_exists(self):
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0x1111111111111111111111111111111111111111",
            status=PaymentAddress.Status.ACTIVE,
        )
        out = io.StringIO()
        with self.assertRaises(CommandError):
            call_command("verify_pr5a_migration", stdout=out)
        self.assertIn("PaymentAddress", out.getvalue())

    def test_fails_when_unpaid_booking_remains(self):
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_profile,
            start_at=now + timedelta(days=2),
            end_at=now + timedelta(days=2, minutes=50),
            status=Booking.Status.CONFIRMED,
            price=Decimal("30.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        out = io.StringIO()
        with self.assertRaises(CommandError):
            call_command("verify_pr5a_migration", stdout=out)
        self.assertIn("UNPAID", out.getvalue())

    def test_fails_when_tenant_payments_enabled(self):
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        out = io.StringIO()
        with self.assertRaises(CommandError):
            call_command("verify_pr5a_migration", stdout=out)
        self.assertIn("payments_enabled", out.getvalue())

    def test_fails_when_immutability_trigger_is_disabled(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE wallet_ledgerentry DISABLE TRIGGER trg_immutable_ledger_entry;"
            )
        try:
            out = io.StringIO()
            with self.assertRaises(CommandError):
                call_command("verify_pr5a_migration", stdout=out)
            self.assertIn("trigger", out.getvalue().lower())
        finally:
            with connection.cursor() as cursor:
                cursor.execute(
                    "ALTER TABLE wallet_ledgerentry ENABLE TRIGGER trg_immutable_ledger_entry;"
                )

    def test_fails_when_unapplied_migrations_exist(self):
        fake_migration = MagicMock(app_label="booking", name="0015_fake")
        out = io.StringIO()
        with patch(
            "payments.management.commands.verify_pr5a_migration.MigrationExecutor.migration_plan",
            return_value=[(fake_migration, False)],
        ):
            with self.assertRaises(CommandError):
                call_command("verify_pr5a_migration", stdout=out)
        self.assertIn("Unapplied migration", out.getvalue())

    def test_invalid_database_alias_raises_command_error(self):
        out = io.StringIO()
        with self.assertRaises(CommandError) as ctx:
            call_command("verify_pr5a_migration", database="nonexistent_db", stdout=out)
        self.assertIn("does not exist in settings.DATABASES", str(ctx.exception))
