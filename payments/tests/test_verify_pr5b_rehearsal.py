from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from payments.models import PaymentAddress, Payout
from wallet.models import LedgerEntry, Wallet
from wallet.services import credit_wallet, get_or_create_wallet


class VerifyPr5bRehearsalCommandTests(TestCase):
    ADDR_1 = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="pr5b_teacher",
            email="pr5b_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher_profile = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher_profile)

        self.student_user = User.objects.create_user(
            username="pr5b_student",
            email="pr5b_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student_user)

    def _provision_active_address(self):
        return PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.ADDR_1,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )

    def test_clean_post_rehearsal_state_passes_and_is_read_only(self):
        self._provision_active_address()
        # Simulate completed rehearsal cycle leaving wallet cleanly at $0.00
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("20.00"),
            idempotency_key="pr5b-verify-credit-1",
            reference_id="pr5b_verify_ref_1",
            description="Rehearsal credit",
        )
        # Debit back to 0.00 via payout ledger entries
        LedgerEntry.objects.create(
            tenant=self.tenant,
            wallet=self.wallet,
            entry_type=LedgerEntry.EntryType.PAYOUT_HOLD,
            amount=Decimal("20.00"),
            settled_after=Decimal("20.00"),
            reserved_after=Decimal("20.00"),
            idempotency_key="pr5b-verify-hold-1",
            reference_id="pr5b_verify_payout_1",
            description="Rehearsal payout hold",
        )
        LedgerEntry.objects.create(
            tenant=self.tenant,
            wallet=self.wallet,
            entry_type=LedgerEntry.EntryType.PAYOUT_SETTLE,
            amount=Decimal("20.00"),
            settled_after=Decimal("0.00"),
            reserved_after=Decimal("0.00"),
            idempotency_key="pr5b-verify-settle-1",
            reference_id="pr5b_verify_payout_1",
            description="Rehearsal payout settle",
        )
        Wallet.objects.filter(pk=self.wallet.pk).update(
            settled_balance=Decimal("0.00"),
            reserved_balance=Decimal("0.00"),
        )
        Payout.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            destination=self.ADDR_1,
            amount_gross=Decimal("20.00"),
            amount_net=Decimal("20.00"),
            status=Payout.Status.COMPLETED,
            external_ref="0xpr5b_rehearsal_tx_1",
        )

        entry_count_before = LedgerEntry.objects.count()
        out = StringIO()
        call_command(
            "verify_pr5b_rehearsal",
            tenant_id=self.tenant.id,
            student_email=self.student_user.email,
            stdout=out,
        )
        output = out.getvalue()

        self.assertIn("PR 5B Rehearsal Verification", output)
        self.assertIn("PASSED", output)
        self.assertIn(self.ADDR_1, output)
        self.assertEqual(LedgerEntry.objects.count(), entry_count_before)

    def test_fails_when_no_active_payment_address(self):
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.ADDR_1,
            status=PaymentAddress.Status.PENDING_ACTIVATION,
            activates_at=timezone.now() + timedelta(hours=24),
        )
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email=self.student_user.email,
                stdout=out,
            )
        self.assertIn("active", out.getvalue().lower())

    def test_fails_when_wallet_has_nonzero_available_balance(self):
        self._provision_active_address()
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("20.00"),
            idempotency_key="pr5b-verify-nonzero-avail",
            reference_id="pr5b_verify_nonzero_avail",
            description="Unsettled credit",
        )

        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email=self.student_user.email,
                stdout=out,
            )
        self.assertIn("available", out.getvalue().lower())

    def test_fails_when_open_booking_hold_exists(self):
        self._provision_active_address()
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_profile,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            status=Booking.Status.CONFIRMED,
            price=Decimal("20.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("20.00"),
        )

        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email=self.student_user.email,
                stdout=out,
            )
        self.assertIn("hold", out.getvalue().lower())

    def test_fails_when_open_payout_exists(self):
        self._provision_active_address()
        Payout.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            destination=self.ADDR_1,
            amount_gross=Decimal("20.00"),
            amount_net=Decimal("20.00"),
            status=Payout.Status.REQUESTED,
        )

        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email=self.student_user.email,
                stdout=out,
            )
        self.assertIn("payout", out.getvalue().lower())

    def test_fails_when_wallet_drift_exists(self):
        self._provision_active_address()
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("20.00"),
            idempotency_key="pr5b-verify-drift-credit",
            reference_id="pr5b_verify_drift_ref",
            description="Credit before drift",
        )
        # Force cached balances to 0.00 while ledger still shows 20.00
        Wallet.objects.filter(pk=self.wallet.pk).update(
            settled_balance=Decimal("0.00"),
            reserved_balance=Decimal("0.00"),
        )

        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email=self.student_user.email,
                stdout=out,
            )
        self.assertIn("reconcil", out.getvalue().lower())

    def test_fails_for_missing_tenant_or_student(self):
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=999999,
                student_email=self.student_user.email,
            )
        with self.assertRaises(CommandError):
            call_command(
                "verify_pr5b_rehearsal",
                tenant_id=self.tenant.id,
                student_email="nobody@example.com",
            )
