from datetime import timedelta
from decimal import Decimal
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib import admin
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import ProtectedError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StudentProfile, Tenant, TermsAcceptance, User
from accounts.services import deactivate_and_anonymize_user
from accounts.tokens import email_verification_token_generator
from accounts.utils import compute_canonical_email_hash
from booking.models import Booking, TrialClaim
from packages.models import PackageOffer, StudentPackage
from payments.models import Order, Payment, Payout
from wallet.models import LedgerEntry
from wallet.services import (
    consume_package_funds,
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reserve_funds,
    settle_booking,
)


class DeactivateAndAnonymizeUserTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_deact",
            email="teacher_deact@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.admin_user = User.objects.create_superuser(
            username="admin_deact",
            email="admin_deact@example.com",
            password="adminpassword123",
        )
        self.student = User.objects.create_user(
            username="alice_student",
            email="alice@example.com",
            password="studentpassword123",
            first_name="Alice",
            last_name="Smith",
            role=User.Role.STUDENT,
            timezone="America/New_York",
            is_email_verified=True,
            pending_email="alice.new@example.com",
        )

    def test_deactivates_and_anonymizes_eligible_user_while_preserving_financials(self):
        avatar_path = default_storage.save(
            "profile_pictures/alice_avatar.jpg", ContentFile(b"fake-avatar-bytes")
        )
        self.addCleanup(
            lambda: default_storage.exists(avatar_path)
            and default_storage.delete(avatar_path)
        )
        student_profile = StudentProfile.objects.get(user=self.student)
        student_profile.profile_picture = avatar_path
        student_profile.save()

        terms = TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=self.student,
            version="2026.1",
            ip_address="127.0.0.1",
            user_agent="TestAgent/1.0",
        )
        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("25.00"),
            idempotency_key="deact-credit-1",
            reference_id="order-1",
            description="Initial credit",
        )
        start_at = timezone.now() - timedelta(days=2)
        booking = Booking.objects.create(
            student=self.student,
            teacher=self.teacher.teacher_profile,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=50),
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("25.00"),
        )
        reserve_funds(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("25.00"),
            idempotency_key="deact-reserve-1",
            reference_id=f"booking_{booking.id}",
            description="Lesson hold",
        )
        settle_booking(
            tenant=self.tenant,
            booking=booking,
            action="consume",
            actor=self.teacher,
            reason=Booking.SettlementReason.COMPLETED,
        )
        booking.status = Booking.Status.COMPLETED
        booking.save()
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.COMPLETED,
            idempotency_key="deact-order-1",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_deact_1",
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        payout = Payout.objects.create(
            tenant=self.tenant,
            student=self.student,
            destination="0x1111111111111111111111111111111111111111",
            amount_gross=Decimal("10.00"),
            amount_net=Decimal("10.00"),
            status=Payout.Status.CANCELLED,
        )

        with self.assertLogs("accounts.services", level="INFO") as log_ctx:
            with self.captureOnCommitCallbacks(execute=True):
                deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        self.student.refresh_from_db()
        student_profile.refresh_from_db()

        self.assertFalse(self.student.is_active)
        self.assertFalse(self.student.has_usable_password())
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )
        self.assertEqual(self.student.username, f"deleted_{self.student.id}")
        self.assertEqual(self.student.first_name, "Anonymized")
        self.assertEqual(self.student.last_name, "User")
        self.assertFalse(self.student.is_email_verified)
        self.assertIsNone(self.student.pending_email)
        self.assertEqual(self.student.timezone, "UTC")

        self.assertFalse(bool(student_profile.profile_picture))
        self.assertFalse(default_storage.exists(avatar_path))

        # Financial and audit records remain intact
        self.assertEqual(LedgerEntry.objects.filter(wallet=wallet).count(), 3)
        self.assertTrue(Order.objects.filter(pk=order.pk).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        self.assertTrue(Payout.objects.filter(pk=payout.pk).exists())
        self.assertTrue(TermsAcceptance.objects.filter(pk=terms.pk).exists())
        self.assertTrue(Booking.objects.filter(pk=booking.pk).exists())

        # Audit log records only non-PII identifiers
        audit_output = "\n".join(log_ctx.output)
        self.assertIn(f"user_id={self.student.id}", audit_output)
        self.assertIn(f"admin_user_id={self.admin_user.id}", audit_output)
        self.assertNotIn("alice@example.com", audit_output)
        self.assertNotIn("alice_student", audit_output)
        self.assertNotIn("Alice", audit_output)
        self.assertNotIn("Smith", audit_output)

    def test_deactivates_user_without_wallet_row(self):
        deactivate_and_anonymize_user(self.student)

        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )

    def test_deactivation_preserves_consumed_trial_claim_without_pii(self):
        email_hash = compute_canonical_email_hash(self.student.email)
        claim = TrialClaim.objects.create(
            tenant=self.tenant,
            canonical_email_hash=email_hash,
            status=TrialClaim.Status.CONSUMED,
        )
        deactivate_and_anonymize_user(self.student)

        self.student.refresh_from_db()
        claim.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertEqual(claim.canonical_email_hash, email_hash)

    def test_rejects_deactivation_when_available_balance_positive(self):
        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("15.00"),
            idempotency_key="deact-avail-1",
            reference_id="order-avail-1",
            description="Remaining credit",
        )

        with self.assertRaises(ValidationError) as ctx:
            deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        msg = str(ctx.exception).lower()
        self.assertIn("available", msg)
        self.assertIn("refund", msg)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
        self.assertEqual(self.student.email, "alice@example.com")

    def test_rejects_deactivation_when_reserved_balance_positive(self):
        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("30.00"),
            idempotency_key="deact-res-credit-1",
            reference_id="order-res-1",
            description="Credit before hold",
        )
        reserve_funds(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("30.00"),
            idempotency_key="deact-res-hold-1",
            reference_id="payout_or_hold_1",
            description="Active hold",
        )

        with self.assertRaises(ValidationError) as ctx:
            deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        msg = str(ctx.exception).lower()
        self.assertIn("reserved", msg)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
        self.assertEqual(self.student.email, "alice@example.com")

    def test_rejects_deactivation_with_pending_or_confirmed_booking(self):
        for offset, booking_status in enumerate(
            [Booking.Status.PENDING, Booking.Status.CONFIRMED]
        ):
            future_start = timezone.now() + timedelta(days=2 + offset)
            with self.subTest(status=booking_status):
                booking = Booking.objects.create(
                    student=self.student,
                    teacher=self.teacher.teacher_profile,
                    start_at=future_start,
                    end_at=future_start + timedelta(minutes=50),
                    duration_minutes=50,
                    status=booking_status,
                )
                with self.assertRaises(ValidationError) as ctx:
                    deactivate_and_anonymize_user(self.student)

                self.assertIn("booking", str(ctx.exception).lower())
                self.student.refresh_from_db()
                self.assertTrue(self.student.is_active)
                booking.delete()

    def test_rejects_deactivation_with_active_dispute(self):
        past_start = timezone.now() - timedelta(days=1)
        Booking.objects.create(
            student=self.student,
            teacher=self.teacher.teacher_profile,
            start_at=past_start,
            end_at=past_start + timedelta(minutes=50),
            duration_minutes=50,
            status=Booking.Status.DISPUTING,
            dispute_opened_at=timezone.now(),
            dispute_reason="Teacher absent",
        )
        with self.assertRaises(ValidationError) as ctx:
            deactivate_and_anonymize_user(self.student)

        self.assertIn("dispute", str(ctx.exception).lower())
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)

    def test_rejects_deactivation_when_package_balance_or_non_forfeited_package_exists(
        self,
    ):
        offer = PackageOffer.objects.filter(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
        ).first()
        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("90.00"),
            idempotency_key="deact-pkg-credit",
            reference_id="order-pkg-1",
            description="Deposit for package",
        )
        lock_package_funds(
            wallet,
            Decimal("90.00"),
            idempotency_key="deact-pkg-lock",
            description="Lock package",
        )
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher.teacher_profile,
            source_offer=offer,
            title=offer.title,
            duration_minutes=offer.duration_minutes,
            total_credits=offer.lesson_count,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            status=StudentPackage.Status.ACTIVE,
        )

        # 1. Blocked by package_balance > 0 (even if available_balance == 0)
        with self.assertRaises(ValidationError) as ctx:
            deactivate_and_anonymize_user(self.student)
        self.assertIn("package", str(ctx.exception).lower())

        # 2. Release/forfeit wallet.package_balance -> 0, but pkg is EXPIRED without forfeited_at
        consume_package_funds(
            wallet,
            Decimal("90.00"),
            idempotency_key="deact-pkg-consume-all",
            description="Consume for test",
            entry_type=LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
        )
        pkg.status = StudentPackage.Status.EXPIRED
        pkg.forfeited_at = None
        pkg.save(update_fields=["status", "forfeited_at"])

        with self.assertRaises(ValidationError) as ctx2:
            deactivate_and_anonymize_user(self.student)
        self.assertIn("package", str(ctx2.exception).lower())

        # 3. Once forfeited_at is recorded (and package_balance == 0), deactivation succeeds
        pkg.forfeited_amount = Decimal("90.00")
        pkg.forfeited_at = timezone.now()
        pkg.save(update_fields=["forfeited_amount", "forfeited_at"])

        deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)

    def test_rejects_deactivation_of_protected_accounts(self):
        staff_user = User.objects.create_user(
            username="staff_guard",
            email="staff_guard@example.com",
            password="password123",
            is_staff=True,
        )
        for protected in [self.admin_user, staff_user, self.teacher]:
            with self.subTest(username=protected.username):
                with self.assertRaises(ValidationError):
                    deactivate_and_anonymize_user(protected, admin_user=self.admin_user)
                protected.refresh_from_db()
                self.assertTrue(protected.is_active)

    def test_flushes_active_sessions_and_logs_out_authenticated_client(self):
        login_resp = self.client.post(
            reverse("accounts:login"),
            {"username": "alice_student", "password": "studentpassword123"},
        )
        self.assertRedirects(login_resp, reverse("booking:student_dashboard"))
        session_key = self.client.session.session_key
        self.assertIsNotNone(session_key)
        self.assertEqual(
            self.client.get(reverse("accounts:profile_settings")).status_code, 200
        )

        with self.captureOnCommitCallbacks(execute=True):
            deactivate_and_anonymize_user(self.student)

        session_store_cls = import_module(settings.SESSION_ENGINE).SessionStore
        self.assertFalse(session_store_cls().exists(session_key))
        self.assertFalse(Session.objects.filter(session_key=session_key).exists())

        next_resp = self.client.get(reverse("accounts:profile_settings"))
        self.assertEqual(next_resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), next_resp.url)

    def test_ignores_expired_sessions_and_skips_side_effects_on_validation_error(self):
        session_store_cls = import_module(settings.SESSION_ENGINE).SessionStore
        expired_store = session_store_cls()
        expired_store["_auth_user_id"] = str(self.student.pk)
        expired_store.save()
        Session.objects.filter(session_key=expired_store.session_key).update(
            expire_date=timezone.now() - timedelta(days=1)
        )

        avatar_path = default_storage.save(
            "profile_pictures/alice_keep.jpg", ContentFile(b"keep-bytes")
        )
        self.addCleanup(
            lambda: default_storage.exists(avatar_path)
            and default_storage.delete(avatar_path)
        )
        student_profile = StudentProfile.objects.get(user=self.student)
        student_profile.profile_picture = avatar_path
        student_profile.save()

        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("5.00"),
            idempotency_key="deact-rollback-side-effect",
            reference_id="ref-rollback",
            description="Block deactivation",
        )

        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(ValidationError):
                deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        self.assertEqual(callbacks, [])
        self.assertTrue(default_storage.exists(avatar_path))
        self.assertTrue(
            Session.objects.filter(session_key=expired_store.session_key).exists()
        )

        # Clear balance, deactivate, and confirm expired session row was not scanned/deleted
        Booking.objects.create(
            student=self.student,
            teacher=self.teacher.teacher_profile,
            start_at=timezone.now() - timedelta(days=3),
            end_at=timezone.now() - timedelta(days=3) + timedelta(minutes=50),
            duration_minutes=50,
            status=Booking.Status.COMPLETED,
            price=Decimal("5.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("5.00"),
        )
        reserve_funds(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("5.00"),
            idempotency_key="deact-rollback-res",
            reference_id="ref-res",
            description="Reserve",
        )
        settle_booking(
            tenant=self.tenant,
            booking=Booking.objects.filter(student=self.student).first(),
            action="consume",
            actor=self.teacher,
            reason=Booking.SettlementReason.COMPLETED,
        )
        with self.captureOnCommitCallbacks(execute=True):
            deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        self.assertTrue(
            Session.objects.filter(session_key=expired_store.session_key).exists()
        )

    def test_deactivated_user_locked_out_of_login_password_reset_and_tokens(self):
        token = email_verification_token_generator.make_token(self.student)
        deactivate_and_anonymize_user(self.student)

        login_resp = self.client.post(
            reverse("accounts:login"),
            {
                "username": f"deleted_{self.student.id}",
                "password": "studentpassword123",
            },
        )
        self.assertFalse(login_resp.wsgi_request.user.is_authenticated)

        self.client.post(
            reverse("accounts:password_reset"),
            {"email": "alice@example.com"},
        )
        self.client.post(
            reverse("accounts:password_reset"),
            {"email": f"deleted_{self.student.id}@anonymized.local"},
        )
        self.assertEqual(len(mail.outbox), 0)

        verified_user, token_status = email_verification_token_generator.check_token(
            token
        )
        self.assertIsNone(verified_user)
        self.assertEqual(token_status, "invalid")

    def test_raw_user_delete_raises_protected_error_for_payout_and_terms(self):
        student_payout = User.objects.create_user(
            username="payout_protect_user",
            email="payout_protect@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        Payout.objects.create(
            tenant=self.tenant,
            student=student_payout,
            destination="0x2222222222222222222222222222222222222222",
            amount_gross=Decimal("10.00"),
            amount_net=Decimal("10.00"),
            status=Payout.Status.CANCELLED,
        )
        with self.assertRaises(ProtectedError):
            student_payout.delete()

        student_terms = User.objects.create_user(
            username="terms_protect_user",
            email="terms_protect@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=student_terms,
            version="2026.1",
            ip_address="127.0.0.1",
        )
        with self.assertRaises(ProtectedError):
            student_terms.delete()

    def test_rejects_already_deactivated_and_anonymized_user(self):
        deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)
        with self.assertRaises(ValidationError) as ctx:
            deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)
        self.assertIn("already deactivated", str(ctx.exception).lower())

    def test_revokes_pending_confirmation_payout_tokens_on_deactivation(self):
        payout = Payout.objects.create(
            tenant=self.tenant,
            student=self.student,
            destination="0x3333333333333333333333333333333333333333",
            amount_gross=Decimal("10.00"),
            amount_net=Decimal("10.00"),
            confirmation_token_hash="abc123tokenhash",
            confirmation_expires_at=timezone.now() + timedelta(hours=12),
            status=Payout.Status.PENDING_CONFIRMATION,
        )
        deactivate_and_anonymize_user(self.student, admin_user=self.admin_user)

        payout.refresh_from_db()
        self.assertEqual(payout.status, Payout.Status.EXPIRED)
        self.assertIsNone(payout.confirmation_token_hash)


class DeactivateUserCommandTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="cmd_teacher",
            email="cmd_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student = User.objects.create_user(
            username="cmd_student",
            email="cmd_student@example.com",
            password="password123",
            first_name="Cmd",
            last_name="Student",
            role=User.Role.STUDENT,
        )

    def test_command_without_force_aborts_when_confirmation_declined(self):
        out = StringIO()
        with patch("builtins.input", return_value="n") as mock_input:
            call_command("deactivate_user", user_id=self.student.id, stdout=out)

        mock_input.assert_called_once()
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
        self.assertEqual(self.student.email, "cmd_student@example.com")
        self.assertIn("cancelled", out.getvalue().lower())

    def test_command_without_force_succeeds_when_confirmation_accepted(self):
        out = StringIO()
        with patch("builtins.input", return_value="y") as mock_input:
            call_command("deactivate_user", user_id=self.student.id, stdout=out)

        mock_input.assert_called_once()
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )

    def test_deactivation_preserves_consumed_trial_claim_without_pii(self):
        email_hash = compute_canonical_email_hash(self.student.email)
        claim = TrialClaim.objects.create(
            tenant=self.tenant,
            canonical_email_hash=email_hash,
            status=TrialClaim.Status.CONSUMED,
        )
        out = StringIO()
        call_command(
            "deactivate_user",
            user_id=self.student.id,
            force_anonymize=True,
            stdout=out,
        )

        self.student.refresh_from_db()
        claim.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertEqual(claim.canonical_email_hash, email_hash)

    def test_command_with_force_anonymize_skips_prompt_and_deactivates(self):
        out = StringIO()
        with patch("builtins.input") as mock_input:
            call_command(
                "deactivate_user",
                user_id=self.student.id,
                force_anonymize=True,
                stdout=out,
            )

        mock_input.assert_not_called()
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(self.student.first_name, "Anonymized")
        self.assertEqual(self.student.last_name, "User")

    def test_command_with_force_anonymize_still_enforces_financial_preconditions(self):
        wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="cmd-force-bal-1",
            reference_id="cmd-force-ref-1",
            description="Balance block test",
        )

        with self.assertRaises(CommandError) as ctx:
            call_command(
                "deactivate_user",
                user_id=self.student.id,
                force_anonymize=True,
                stdout=StringIO(),
            )

        self.assertIn("available", str(ctx.exception).lower())
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)

    def test_command_raises_command_error_for_missing_user(self):
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "deactivate_user",
                user_id=999999,
                force_anonymize=True,
                stdout=StringIO(),
            )
        self.assertIn("does not exist", str(ctx.exception).lower())


class UserAdminDeactivationSafeguardTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.superuser = User.objects.create_superuser(
            username="admin_safeguard",
            email="admin_safeguard@example.com",
            password="adminpassword123",
        )
        self.student = User.objects.create_user(
            username="admin_target_student",
            email="admin_target@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )

    def test_user_admin_disallows_delete_permission_and_bulk_delete_action(self):
        user_admin = admin.site._registry[User]
        request = self.factory.get("/admin/accounts/user/")
        request.user = self.superuser

        self.assertFalse(user_admin.has_delete_permission(request))
        self.assertFalse(user_admin.has_delete_permission(request, self.student))
        self.assertNotIn("delete_selected", user_admin.get_actions(request))

    def test_user_admin_deactivate_action_handles_eligible_and_blocked_users(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore

        blocked = User.objects.create_user(
            username="admin_blocked_staff",
            email="admin_blocked_staff@example.com",
            password="password123",
            is_staff=True,
        )
        user_admin = admin.site._registry[User]
        request = self.factory.post("/admin/accounts/user/")
        request.user = self.superuser
        request.session = SessionStore()
        messages_storage = FallbackStorage(request)
        request._messages = messages_storage

        queryset = User.objects.filter(pk__in=[self.student.pk, blocked.pk])
        user_admin.deactivate_and_anonymize_selected(request, queryset)

        self.student.refresh_from_db()
        blocked.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(
            self.student.email, f"deleted_{self.student.id}@anonymized.local"
        )
        self.assertTrue(blocked.is_active)
