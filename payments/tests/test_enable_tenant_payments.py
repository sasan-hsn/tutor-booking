import io
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from payments.models import PaymentAddress
from wallet.models import Wallet
from wallet.services import credit_wallet, get_or_create_wallet


class EnableTenantPaymentsCommandTests(TestCase):
    VALID_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="pr5c_cmd_teacher",
            email="pr5c_cmd_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.student_user = User.objects.create_user(
            username="pr5c_cmd_student",
            email="pr5c_cmd_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDR,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )

    def test_dry_run_without_confirm_checks_prerequisites_and_does_not_mutate(self):
        now = timezone.now()
        unpaid_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )

        out = io.StringIO()
        call_command("enable_tenant_payments", tenant_id=self.tenant.id, stdout=out)
        output = out.getvalue()

        self.tenant.refresh_from_db()
        unpaid_booking.refresh_from_db()
        self.assertFalse(self.tenant.payments_enabled)
        self.assertEqual(unpaid_booking.payment_status, Booking.PaymentStatus.UNPAID)
        self.assertIn("DRY RUN", output)
        self.assertIn("1", output)

    def test_confirm_migrates_unpaid_bookings_preserves_others_and_enables_payments(
        self,
    ):
        now = timezone.now()
        unpaid_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        free_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=2),
            end_at=now + timedelta(days=2, minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            price=Decimal("0.00"),
            payment_status=Booking.PaymentStatus.NOT_REQUIRED,
        )
        reserved_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=3),
            end_at=now + timedelta(days=3, minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("25.00"),
        )

        out = io.StringIO()
        call_command(
            "enable_tenant_payments",
            tenant_id=self.tenant.id,
            confirm=True,
            stdout=out,
        )
        output = out.getvalue()

        self.tenant.refresh_from_db()
        unpaid_booking.refresh_from_db()
        free_booking.refresh_from_db()
        reserved_booking.refresh_from_db()

        self.assertTrue(self.tenant.payments_enabled)
        self.assertEqual(
            unpaid_booking.payment_status, Booking.PaymentStatus.LEGACY_EXTERNAL
        )
        self.assertEqual(
            free_booking.payment_status, Booking.PaymentStatus.NOT_REQUIRED
        )
        self.assertEqual(
            reserved_booking.payment_status, Booking.PaymentStatus.RESERVED
        )
        self.assertIn("payments_enabled=True", output)

    def test_rerunning_confirm_on_already_enabled_tenant_is_idempotent(self):
        call_command(
            "enable_tenant_payments",
            tenant_id=self.tenant.id,
            confirm=True,
            stdout=io.StringIO(),
        )
        out = io.StringIO()
        call_command(
            "enable_tenant_payments",
            tenant_id=self.tenant.id,
            confirm=True,
            stdout=out,
        )
        self.tenant.refresh_from_db()
        self.assertTrue(self.tenant.payments_enabled)
        self.assertIn("already enabled", out.getvalue().lower())

    def test_fails_when_terms_file_missing(self):
        with patch(
            "payments.services.load_terms_markdown",
            side_effect=FileNotFoundError("missing terms"),
        ):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_tenant_payments",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("terms", str(ctx.exception).lower())
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.payments_enabled)

    @override_settings(TERMS_CURRENT_VERSION="2099.9")
    def test_fails_when_terms_version_mismatches_settings(self):
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "enable_tenant_payments",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )
        self.assertIn(settings.TERMS_CURRENT_VERSION, str(ctx.exception))
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.payments_enabled)

    def test_fails_when_no_active_payment_address(self):
        self.active_address.delete()
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "enable_tenant_payments",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )
        self.assertIn("paymentaddress", str(ctx.exception).lower().replace(" ", ""))
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.payments_enabled)

    def test_fails_when_wallet_reconciliation_drift_exists_and_does_not_migrate_bookings(
        self,
    ):
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="pr5c-drift-seed",
            reference_id="pr5c_drift_ref",
            description="Drift seed",
        )
        Wallet.objects.filter(pk=wallet.pk).update(settled_balance=Decimal("0.00"))

        now = timezone.now()
        unpaid_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )

        with self.assertRaises(CommandError) as ctx:
            call_command(
                "enable_tenant_payments",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )
        self.assertIn("reconcil", str(ctx.exception).lower())
        self.tenant.refresh_from_db()
        unpaid_booking.refresh_from_db()
        self.assertFalse(self.tenant.payments_enabled)
        self.assertEqual(unpaid_booking.payment_status, Booking.PaymentStatus.UNPAID)

    def test_fails_when_tenant_missing(self):
        with self.assertRaises(CommandError):
            call_command(
                "enable_tenant_payments",
                tenant_id=999999,
                confirm=True,
                stdout=io.StringIO(),
            )
