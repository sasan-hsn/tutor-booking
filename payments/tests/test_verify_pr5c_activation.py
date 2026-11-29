import io
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from payments.models import PaymentAddress
from wallet.models import Wallet
from wallet.services import credit_wallet, get_or_create_wallet


class VerifyPr5cActivationCommandTests(TestCase):
    VALID_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="pr5c_verify_teacher",
            email="pr5c_verify_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.student_user = User.objects.create_user(
            username="pr5c_verify_student",
            email="pr5c_verify_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDR,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

    def test_clean_post_cutover_state_passes(self):
        out = io.StringIO()
        call_command(
            "verify_pr5c_activation",
            tenant_id=self.tenant.id,
            stdout=out,
        )
        output = out.getvalue()
        self.assertIn("PR 5C Activation Verification", output)
        self.assertIn("PASSED", output)

    def test_fails_when_payments_enabled_is_false(self):
        self.tenant.payments_enabled = False
        self.tenant.save(update_fields=["payments_enabled"])
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5c_activation",
                tenant_id=self.tenant.id,
                stdout=io.StringIO(),
            )

    def test_fails_when_unpaid_booking_exists(self):
        self.tenant.payments_enabled = False
        self.tenant.save(update_fields=["payments_enabled"])
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        out = io.StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5c_activation",
                tenant_id=self.tenant.id,
                stdout=out,
            )
        self.assertIn("UNPAID", out.getvalue())

    @override_settings(TERMS_CURRENT_VERSION="2099.9")
    def test_fails_when_terms_version_mismatches(self):
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5c_activation",
                tenant_id=self.tenant.id,
                stdout=io.StringIO(),
            )

    def test_fails_when_reconciliation_drift_exists(self):
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="pr5c-verify-drift-seed",
            reference_id="pr5c_verify_drift",
            description="Drift seed",
        )
        Wallet.objects.filter(pk=wallet.pk).update(settled_balance=Decimal("0.00"))
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5c_activation",
                tenant_id=self.tenant.id,
                stdout=io.StringIO(),
            )
