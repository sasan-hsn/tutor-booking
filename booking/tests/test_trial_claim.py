from datetime import time, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance
from accounts.rate_limiting import TRIAL_BOOKING_IP_LIMIT
from accounts.services import deactivate_and_anonymize_user
from accounts.utils import compute_canonical_email_hash
from booking.models import Booking, RegularAvailability, TrialClaim
from booking.services import (
    create_booking_with_hold,
    expire_stale_bookings,
    finalize_booking_settlement,
    is_trial_eligible,
    open_dispute,
    resolve_dispute,
    settle_trial_claim_for_booking,
)
from booking.tasks import auto_complete_lessons_task, expire_disputes_task
from wallet.services import credit_wallet, get_or_create_wallet

User = get_user_model()


class TrialClaimModelTests(TestCase):
    def setUp(self):
        self.teacher_1 = User.objects.create_user(
            username="teacher_claim_1",
            email="teacher_claim_1@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant_1 = Tenant.objects.get(
            teacher_profile=self.teacher_1.teacher_profile
        )
        self.teacher_2 = User.objects.create_user(
            username="teacher_claim_2",
            email="teacher_claim_2@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant_2 = Tenant.objects.get(
            teacher_profile=self.teacher_2.teacher_profile
        )

    def test_trial_claim_is_tenant_scoped_and_enforces_unique_hash_per_tenant(self):
        email_hash = compute_canonical_email_hash("Alice.Smith+1@gmail.com")
        claim_1 = TrialClaim.objects.create(
            tenant=self.tenant_1,
            canonical_email_hash=email_hash,
            status=TrialClaim.Status.ACTIVE_HOLD,
        )
        self.assertEqual(claim_1.timely_cancel_count, 0)
        self.assertIsNotNone(claim_1.first_claimed_at)
        self.assertIsNotNone(claim_1.updated_at)

        # Same hash on a second tenant is permitted
        claim_2 = TrialClaim.objects.create(
            tenant=self.tenant_2,
            canonical_email_hash=email_hash,
            status=TrialClaim.Status.CONSUMED,
        )
        self.assertNotEqual(claim_1.pk, claim_2.pk)

        # Duplicate hash within the same tenant raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TrialClaim.objects.create(
                    tenant=self.tenant_1,
                    canonical_email_hash=email_hash,
                    status=TrialClaim.Status.RELEASED,
                )


class TrialEligibilitySettlementAndRescheduleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_trial_rules",
            email="teacher_trial_rules@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("30.00")
        self.teacher.lesson_price_25 = Decimal("18.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("0.00")
        self.teacher.trial_duration_minutes = 25
        self.teacher.instant_tutoring_enabled = True
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.student_user = User.objects.create_user(
            username="student_trial_rules",
            email="student.rules@gmail.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="TestSuite",
        )
        self.student_hash = compute_canonical_email_hash(self.student_user.email)

        self.teacher_client = self.client_class()
        self.teacher_client.force_login(self.teacher_user)
        self.student_client = self.client_class()
        self.student_client.force_login(self.student_user)

        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=4)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(8, 0),
            end_time=time(20, 0),
        )
        self.slot_1 = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.tz
        )
        self.slot_2 = timezone.datetime.combine(
            self.future_day, time(12, 0), tzinfo=self.tz
        )
        self.slot_3 = timezone.datetime.combine(
            self.future_day, time(14, 0), tzinfo=self.tz
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _book_free_trial(self, slot):
        resp = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": slot.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        return Booking.objects.get(pk=resp.json()["booking_id"])

    def _get_claim(self) -> TrialClaim:
        return TrialClaim.objects.get(
            tenant=self.tenant, canonical_email_hash=self.student_hash
        )

    def test_teacher_declined_trial_restores_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        self.assertEqual(self._get_claim().status, TrialClaim.Status.ACTIVE_HOLD)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

        resp = self.teacher_client.post(
            reverse("booking:respond_to_booking", kwargs={"booking_id": booking.id}),
            {"action": "decline"},
        )
        self.assertEqual(resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.TEACHER_DECLINED
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

    def test_teacher_cancelled_trial_restores_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        self.teacher_client.post(
            reverse("booking:respond_to_booking", kwargs={"booking_id": booking.id}),
            {"action": "accept"},
        )

        resp = self.teacher_client.post(
            reverse("booking:cancel_lesson", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.TEACHER_CANCELLED
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

    def test_not_held_teacher_fault_restores_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        past_start = timezone.now() - timedelta(hours=2)
        booking.status = Booking.Status.CONFIRMED
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save()

        resp = self.teacher_client.post(
            reverse("booking:mark_lesson_not_held", kwargs={"booking_id": booking.id}),
            {"fault_party": "teacher"},
        )
        self.assertEqual(resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.NOT_HELD_TEACHER_FAULT
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

    def test_expired_pending_trial_restores_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        past_start = timezone.now() - timedelta(hours=2)
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save()

        expired_count = expire_stale_bookings(teacher=self.teacher)
        self.assertEqual(expired_count, 1)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.EXPIRED_PENDING
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

    def test_completed_trial_permanently_consumes_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        past_start = timezone.now() - timedelta(hours=2)
        booking.status = Booking.Status.CONFIRMED
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save()

        resp = self.teacher_client.post(
            reverse("booking:complete_lesson", kwargs={"booking_id": booking.id}),
            {"note": "Great trial"},
        )
        self.assertEqual(resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(booking.settlement_reason, Booking.SettlementReason.COMPLETED)
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

    def test_student_absent_permanently_consumes_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        past_start = timezone.now() - timedelta(hours=2)
        booking.status = Booking.Status.CONFIRMED
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save()

        resp = self.teacher_client.post(
            reverse("booking:mark_lesson_not_held", kwargs={"booking_id": booking.id}),
            {"fault_party": "student"},
        )
        self.assertEqual(resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.STUDENT_ABSENT
        )
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

        second_attempt = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_2.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(second_attempt.status_code, 400)

    def test_late_cancel_less_than_24h_permanently_consumes_eligibility(self):
        booking = self._book_free_trial(self.slot_1)
        soon_start = timezone.now() + timedelta(hours=6)
        booking.status = Booking.Status.CONFIRMED
        booking.start_at = soon_start
        booking.end_at = soon_start + timedelta(minutes=25)
        booking.save()

        req_resp = self.student_client.post(
            reverse("booking:request_cancellation", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(req_resp.status_code, 200)

        accept_resp = self.teacher_client.post(
            reverse("booking:respond_to_booking", kwargs={"booking_id": booking.id}),
            {"action": "accept"},
        )
        self.assertEqual(accept_resp.status_code, 200)

        booking.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.LATE_CANCEL
        )
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

    def test_timely_student_cancel_allows_one_reschedule_and_second_consumes(self):
        # First trial booked and timely cancelled (>24h before start) -> 1 reschedule left
        booking_1 = self._book_free_trial(self.slot_1)
        booking_1.status = Booking.Status.CONFIRMED
        booking_1.save()

        cancel_1 = self.student_client.post(
            reverse(
                "booking:cancel_lesson_student", kwargs={"booking_id": booking_1.id}
            )
        )
        self.assertEqual(cancel_1.status_code, 200)

        booking_1.refresh_from_db()
        claim = self._get_claim()
        self.assertEqual(
            booking_1.settlement_reason, Booking.SettlementReason.STUDENT_CANCELLED
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 1)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

        # Teacher cancelling an intervening trial attempt does NOT burn the 1 reschedule
        booking_teacher_cancel = self._book_free_trial(self.slot_2)
        self.teacher_client.post(
            reverse(
                "booking:cancel_lesson",
                kwargs={"booking_id": booking_teacher_cancel.id},
            )
        )
        claim.refresh_from_db()
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 1)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

        # Second timely student cancel permanently consumes trial eligibility
        booking_2 = self._book_free_trial(self.slot_2)
        booking_2.status = Booking.Status.CONFIRMED
        booking_2.save()

        cancel_2 = self.student_client.post(
            reverse(
                "booking:cancel_lesson_student", kwargs={"booking_id": booking_2.id}
            )
        )
        self.assertEqual(cancel_2.status_code, 200)

        claim.refresh_from_db()
        self.assertEqual(claim.timely_cancel_count, 2)
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

        third_attempt = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_3.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(third_attempt.status_code, 400)

    def test_paid_trial_auto_complete_and_dispute_outcomes_update_trial_claim(self):
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["trial_price"])
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="paid-trial-seed",
            reference_id="paid_trial_seed",
            description="Seed",
        )

        # Dispute resolved in student favor restores eligibility
        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_1,
            lesson_option="trial",
        )
        past_end = timezone.now() - timedelta(hours=2)
        b1.status = Booking.Status.CONFIRMED
        b1.start_at = past_end - timedelta(minutes=25)
        b1.end_at = past_end
        b1.save()
        open_dispute(booking=b1, student=self.student_user, reason="Teacher no-show")
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))
        resolve_dispute(
            tenant=self.tenant,
            booking=b1,
            teacher_user=self.teacher_user,
            resolution=Booking.DisputeResolution.STUDENT_FAVOR,
        )
        self.assertEqual(self._get_claim().status, TrialClaim.Status.RELEASED)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

        # Auto-complete task after 48h consumes eligibility
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_2,
            lesson_option="trial",
        )
        old_end = timezone.now() - timedelta(hours=50)
        b2.status = Booking.Status.CONFIRMED
        b2.start_at = old_end - timedelta(minutes=25)
        b2.end_at = old_end
        b2.save()
        auto_complete_lessons_task()
        self.assertEqual(self._get_claim().status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

    def test_paid_trial_dispute_expiry_and_teacher_favor_update_trial_claim(self):
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["trial_price"])
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="paid-trial-dispute-seed",
            reference_id="paid_trial_dispute_seed",
            description="Seed",
        )

        # Dispute auto-expiry restores eligibility
        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_1,
            lesson_option="trial",
        )
        b1.status = Booking.Status.DISPUTING
        b1.start_at = timezone.now() - timedelta(days=9)
        b1.end_at = timezone.now() - timedelta(days=9) + timedelta(minutes=25)
        b1.dispute_opened_at = timezone.now() - timedelta(days=8)
        b1.save()
        expire_disputes_task()
        self.assertEqual(self._get_claim().status, TrialClaim.Status.RELEASED)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

        # Dispute resolved in teacher favor consumes eligibility
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_2,
            lesson_option="trial",
        )
        b2.status = Booking.Status.CONFIRMED
        b2.start_at = timezone.now() - timedelta(hours=3)
        b2.end_at = timezone.now() - timedelta(hours=2)
        b2.save()
        open_dispute(booking=b2, student=self.student_user, reason="Issue")
        resolve_dispute(
            tenant=self.tenant,
            booking=b2,
            teacher_user=self.teacher_user,
            resolution=Booking.DisputeResolution.TEACHER_FAVOR,
        )
        self.assertEqual(self._get_claim().status, TrialClaim.Status.CONSUMED)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

    def test_failed_trial_booking_rollback_does_not_leak_active_hold(self):
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["trial_price"])
        # Student has $0.00 wallet -> InsufficientBalanceError -> atomic rollback
        resp = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 402)
        self.assertFalse(
            TrialClaim.objects.filter(
                tenant=self.tenant, canonical_email_hash=self.student_hash
            ).exists()
        )
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))


class CrossAccountAliasAndDeactivationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_alias_guard",
            email="teacher_alias_guard@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("30.00")
        self.teacher.lesson_price_25 = Decimal("18.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("0.00")
        self.teacher.trial_duration_minutes = 25
        self.teacher.save()
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=5)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(18, 0),
        )
        self.slot_1 = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.tz
        )
        self.slot_2 = timezone.datetime.combine(
            self.future_day, time(12, 0), tzinfo=self.tz
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _signup_and_verify(self, *, first_name: str, email: str):
        signup_resp = self.client.post(
            reverse("accounts:student_signup"),
            {
                "first_name": first_name,
                "email": email,
                "password1": "ComplexPass123!",
                "timezone": "UTC",
            },
        )
        self.assertEqual(signup_resp.status_code, 302)
        user = User.objects.get(email=email.strip().lower())
        user.is_email_verified = True
        user.save(update_fields=["is_email_verified"])
        TermsAcceptance.objects.create(
            user=user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="TestSuite",
        )
        self.client.force_login(user)
        return user

    def test_secondary_gmail_alias_can_register_but_is_denied_trial_when_active_or_consumed(
        self,
    ):
        user_1 = self._signup_and_verify(
            first_name="Alice", email="alice.learner@gmail.com"
        )
        book_1 = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(book_1.status_code, 200)

        # Secondary account using Gmail dots + +tag + googlemail.com registers normally
        user_2 = self._signup_and_verify(
            first_name="AliceTwo", email="a.l.i.c.e.learner+alias@googlemail.com"
        )
        self.assertNotEqual(user_1.pk, user_2.pk)
        self.assertFalse(is_trial_eligible(self.teacher, user_2))

        # Booking a trial on the alias account is denied (ACTIVE_HOLD)
        book_2 = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_2.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(book_2.status_code, 400)
        self.assertIn("not eligible for a trial", book_2.json()["error"].lower())

        # Navigating to student_booking with ?lesson_option=trial falls back to regular_25
        booking_page = self.client.get(
            reverse("booking:student_booking"), {"lesson_option": "trial"}
        )
        self.assertEqual(booking_page.status_code, 200)
        self.assertTrue(booking_page.context["trial_ineligible_fallback"])
        self.assertEqual(booking_page.context["selected_option"]["key"], "regular_25")

        # Complete user_1's booking -> CONSUMED; user_2 remains ineligible
        booking_1 = Booking.objects.get(pk=book_1.json()["booking_id"])
        past_start = timezone.now() - timedelta(hours=2)
        booking_1.status = Booking.Status.CONFIRMED
        booking_1.start_at = past_start
        booking_1.end_at = past_start + timedelta(minutes=25)
        booking_1.save()
        teacher_client = self.client_class()
        teacher_client.force_login(self.teacher_user)
        teacher_client.post(
            reverse("booking:complete_lesson", kwargs={"booking_id": booking_1.id})
        )
        self.assertFalse(is_trial_eligible(self.teacher, user_2))

    def test_deactivated_and_reregistered_user_with_same_canonical_email_is_denied_trial(
        self,
    ):
        user_1 = self._signup_and_verify(
            first_name="Bob", email="bob.learner+v1@gmail.com"
        )
        book_1 = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(book_1.status_code, 200)

        booking_1 = Booking.objects.get(pk=book_1.json()["booking_id"])
        past_start = timezone.now() - timedelta(hours=2)
        booking_1.status = Booking.Status.CONFIRMED
        booking_1.start_at = past_start
        booking_1.end_at = past_start + timedelta(minutes=25)
        booking_1.save()
        teacher_client = self.client_class()
        teacher_client.force_login(self.teacher_user)
        teacher_client.post(
            reverse("booking:complete_lesson", kwargs={"booking_id": booking_1.id})
        )

        # Deactivate & anonymize user_1 PII
        deactivate_and_anonymize_user(user_1)
        user_1.refresh_from_db()
        self.assertFalse(user_1.is_active)
        self.assertEqual(user_1.email, f"deleted_{user_1.id}@anonymized.local")
        self.assertEqual(user_1.first_name, "Anonymized")

        # TrialClaim persists untouched with canonical hash
        expected_hash = compute_canonical_email_hash("boblearner@gmail.com")
        claim = TrialClaim.objects.get(
            tenant=self.tenant, canonical_email_hash=expected_hash
        )
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)

        # Re-registering with the exact same canonical email succeeds, but Trial is denied
        user_2 = self._signup_and_verify(
            first_name="BobAgain", email="bob.learner+v1@gmail.com"
        )
        self.assertTrue(user_2.is_active)
        self.assertFalse(is_trial_eligible(self.teacher, user_2))
        retry_book = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_2.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(retry_book.status_code, 400)

    def test_trial_claim_is_isolated_per_tenant(self):
        other_teacher_user = User.objects.create_user(
            username="other_teacher_iso",
            email="other_teacher_iso@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        other_teacher = other_teacher_user.teacher_profile
        other_teacher.offers_trial = True
        other_teacher.save()

        user_1 = self._signup_and_verify(
            first_name="Cara", email="cara.student@outlook.com"
        )
        resp = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(is_trial_eligible(self.teacher, user_1))
        self.assertTrue(is_trial_eligible(other_teacher, user_1))

    def test_excessive_trial_submissions_from_same_ip_receive_429_without_blocking_regular(
        self,
    ):
        slots = [
            timezone.datetime.combine(self.future_day, time(hour, 0), tzinfo=self.tz)
            for hour in range(9, 16)
        ]
        for idx in range(TRIAL_BOOKING_IP_LIMIT):
            user = User.objects.create_user(
                username=f"trial_burst_{idx}",
                email=f"trial_burst_{idx}@example.com",
                password="password123",
                role=User.Role.STUDENT,
                is_email_verified=True,
            )
            TermsAcceptance.objects.create(
                user=user,
                tenant=self.tenant,
                version=settings.TERMS_CURRENT_VERSION,
                ip_address="198.51.100.9",
                user_agent="TestSuite",
            )
            self.client.force_login(user)
            resp = self.client.post(
                reverse("booking:book_slot"),
                {"start_at": slots[idx].isoformat(), "lesson_option": "trial"},
                REMOTE_ADDR="198.51.100.9",
            )
            self.assertEqual(resp.status_code, 200)

        extra_user = User.objects.create_user(
            username="trial_burst_blocked",
            email="trial_burst_blocked@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        TermsAcceptance.objects.create(
            user=extra_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="198.51.100.9",
            user_agent="TestSuite",
        )
        self.client.force_login(extra_user)
        throttled = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": slots[-1].isoformat(), "lesson_option": "trial"},
            REMOTE_ADDR="198.51.100.9",
        )
        self.assertEqual(throttled.status_code, 429)
        self.assertIn("Retry-After", throttled.headers)
        self.assertIn("too many", throttled.json()["error"].lower())

        # Regular paid booking from the same IP is NOT throttled by the trial burst limit
        wallet = get_or_create_wallet(self.tenant, extra_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("40.00"),
            idempotency_key="regular-after-trial-burst",
            reference_id="regular_after_trial_burst",
            description="Seed",
        )
        regular_resp = self.client.post(
            reverse("booking:book_slot"),
            {"start_at": slots[-1].isoformat(), "lesson_option": "regular_50"},
            REMOTE_ADDR="198.51.100.9",
        )
        self.assertEqual(regular_resp.status_code, 200)


class TrialClaimRegressionAndBackfillTests(TestCase):
    def setUp(self):
        cache.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_reg_412",
            email="teacher_reg_412@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("30.00")
        self.teacher.lesson_price_25 = Decimal("18.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("0.00")
        self.teacher.trial_duration_minutes = 25
        self.teacher.instant_tutoring_enabled = True
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.student_user = User.objects.create_user(
            username="student_reg_412",
            email="reg.learner@gmail.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="TestSuite",
        )
        self.student_client = self.client_class()
        self.student_client.force_login(self.student_user)

        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=4)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(8, 0),
            end_time=time(20, 0),
        )
        self.slot_1 = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.tz
        )
        self.slot_2 = timezone.datetime.combine(
            self.future_day, time(12, 0), tzinfo=self.tz
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_regular_cancelled_settlements_do_not_block_trial_eligibility(self):
        past = timezone.now() - timedelta(days=2)
        for idx, reason_val in enumerate(
            [
                Booking.SettlementReason.LATE_CANCEL,
                Booking.SettlementReason.STUDENT_ABSENT,
                Booking.SettlementReason.STUDENT_CANCELLED,
                Booking.SettlementReason.TEACHER_CANCELLED,
            ]
        ):
            start_dt = past + timedelta(hours=idx)
            Booking.objects.create(
                student=self.student_user,
                teacher=self.teacher,
                start_at=start_dt,
                end_at=start_dt + timedelta(minutes=50),
                duration_minutes=50,
                lesson_type=Booking.LessonType.REGULAR,
                status=Booking.Status.CANCELLED,
                payment_status=Booking.PaymentStatus.CONSUMED,
                settlement_reason=reason_val,
            )

        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))
        resp = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 200)

    def test_student_cancelled_settlement_is_idempotent_across_replays(self):
        resp_1 = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp_1.status_code, 200)
        booking_1 = Booking.objects.get(pk=resp_1.json()["booking_id"])
        booking_1.status = Booking.Status.CANCELLED
        booking_1.save(update_fields=["status", "updated_at"])

        finalize_booking_settlement(
            booking=booking_1,
            action="release",
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            actor=self.student_user,
            tenant=self.tenant,
        )
        # Replaying finalize_booking_settlement on the same booking must not double-count
        finalize_booking_settlement(
            booking=booking_1,
            action="release",
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            actor=self.student_user,
            tenant=self.tenant,
        )

        claim = TrialClaim.objects.get(
            tenant=self.tenant,
            canonical_email_hash=compute_canonical_email_hash(self.student_user.email),
        )
        self.assertEqual(claim.timely_cancel_count, 1)
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)

        # Book a second trial (claim is back in ACTIVE_HOLD) and replay settle directly on booking_1
        resp_2 = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_2.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp_2.status_code, 200)
        settle_trial_claim_for_booking(
            booking_1,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            tenant=self.tenant,
        )

        claim.refresh_from_db()
        self.assertEqual(claim.timely_cancel_count, 1)
        self.assertEqual(claim.status, TrialClaim.Status.ACTIVE_HOLD)

    def test_pending_trial_cancel_inside_24h_consumes_without_burning_timely_reschedule(
        self,
    ):
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["trial_price"])
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("10.00"),
            idempotency_key="pending-lt24h-seed",
            reference_id="pending_lt24h_seed",
            description="Seed",
        )

        soon_start = timezone.now() + timedelta(hours=6)
        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_1,
            lesson_option="trial",
        )
        booking.start_at = soon_start
        booking.end_at = soon_start + timedelta(minutes=25)
        booking.save(update_fields=["start_at", "end_at"])

        cancel_resp = self.student_client.post(
            reverse("booking:cancel_lesson_student", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(cancel_resp.status_code, 200)

        booking.refresh_from_db()
        wallet.refresh_from_db()
        claim = booking.trial_claim
        claim.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.RELEASED)
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.LATE_CANCEL
        )
        self.assertEqual(wallet.available_balance, Decimal("10.00"))
        self.assertEqual(claim.status, TrialClaim.Status.CONSUMED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertFalse(is_trial_eligible(self.teacher, self.student_user))

    def test_pending_trial_cancel_past_start_at_expires_and_restores_eligibility(self):
        resp = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 200)
        booking = Booking.objects.get(pk=resp.json()["booking_id"])
        past_start = timezone.now() - timedelta(hours=1)
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save(update_fields=["start_at", "end_at"])

        cancel_resp = self.student_client.post(
            reverse("booking:cancel_lesson_student", kwargs={"booking_id": booking.id})
        )
        self.assertEqual(cancel_resp.status_code, 400)

        booking.refresh_from_db()
        claim = booking.trial_claim
        claim.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.EXPIRED_PENDING
        )
        self.assertEqual(claim.status, TrialClaim.Status.RELEASED)
        self.assertEqual(claim.timely_cancel_count, 0)
        self.assertTrue(is_trial_eligible(self.teacher, self.student_user))

    def test_is_trial_eligible_expires_stale_pending_hold_across_aliases(self):
        resp = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.slot_1.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(resp.status_code, 200)
        booking = Booking.objects.get(pk=resp.json()["booking_id"])

        alias_user = User.objects.create_user(
            username="alias_stale_check",
            email="r.e.g.l.e.a.r.n.e.r+alias@googlemail.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        # Future pending hold blocks alias
        self.assertFalse(is_trial_eligible(self.teacher, alias_user))

        # Once start_at passes, alias eligibility check expires the stale hold automatically
        past_start = timezone.now() - timedelta(minutes=15)
        booking.start_at = past_start
        booking.end_at = past_start + timedelta(minutes=25)
        booking.save(update_fields=["start_at", "end_at"])

        self.assertTrue(is_trial_eligible(self.teacher, alias_user))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(
            booking.settlement_reason, Booking.SettlementReason.EXPIRED_PENDING
        )

    def test_auto_complete_batch_routes_through_finalize_booking_settlement(self):
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["trial_price"])
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("20.00"),
            idempotency_key="batch-finalize-seed",
            reference_id="batch_finalize_seed",
            description="Seed",
        )
        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_1,
            lesson_option="trial",
        )
        old_end = timezone.now() - timedelta(hours=50)
        booking.status = Booking.Status.CONFIRMED
        booking.start_at = old_end - timedelta(minutes=25)
        booking.end_at = old_end
        booking.save()

        with patch(
            "booking.tasks.finalize_booking_settlement",
            wraps=finalize_booking_settlement,
        ) as spy_finalize:
            completed = auto_complete_lessons_task()

        self.assertEqual(completed, 1)
        spy_finalize.assert_called_once()
        booking.refresh_from_db()
        booking.trial_claim.refresh_from_db()
        self.assertTrue(booking.trial_claim_settled)
        self.assertEqual(booking.settlement_reason, Booking.SettlementReason.COMPLETED)
        self.assertEqual(booking.trial_claim.status, TrialClaim.Status.CONSUMED)

    def test_backfill_trial_claims_command_handles_history_and_is_idempotent(self):
        base_dt = timezone.now() - timedelta(days=10)

        def _legacy_trial(student, *, offset_hours, status, reason=None):
            start_dt = base_dt + timedelta(hours=offset_hours)
            return Booking.objects.create(
                student=student,
                teacher=self.teacher,
                start_at=start_dt,
                end_at=start_dt + timedelta(minutes=25),
                duration_minutes=25,
                lesson_type=Booking.LessonType.TRIAL,
                status=status,
                payment_status=Booking.PaymentStatus.NOT_REQUIRED,
                settlement_reason=reason,
            )

        u_completed = User.objects.create_user(
            username="bf_completed",
            email="BF.Completed+1@gmail.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        u_one_cancel_pending = User.objects.create_user(
            username="bf_resched_pending",
            email="bf.resched@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        u_two_cancels = User.objects.create_user(
            username="bf_two_cancels",
            email="bf.twocancel@gmail.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        u_declined = User.objects.create_user(
            username="bf_declined",
            email="bf.declined@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        u_anon = User.objects.create_user(
            username="bf_anon",
            email="deleted_999@anonymized.local",
            password="password123",
            role=User.Role.STUDENT,
        )

        b_comp = _legacy_trial(
            u_completed,
            offset_hours=1,
            status=Booking.Status.COMPLETED,
            reason=Booking.SettlementReason.COMPLETED,
        )
        b_resched_1 = _legacy_trial(
            u_one_cancel_pending,
            offset_hours=2,
            status=Booking.Status.CANCELLED,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
        )
        b_resched_pending = _legacy_trial(
            u_one_cancel_pending,
            offset_hours=200,
            status=Booking.Status.PENDING,
            reason=None,
        )
        b_two_1 = _legacy_trial(
            u_two_cancels,
            offset_hours=3,
            status=Booking.Status.CANCELLED,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
        )
        b_two_2 = _legacy_trial(
            u_two_cancels,
            offset_hours=4,
            status=Booking.Status.CANCELLED,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
        )
        b_dec = _legacy_trial(
            u_declined,
            offset_hours=5,
            status=Booking.Status.CANCELLED,
            reason=Booking.SettlementReason.TEACHER_DECLINED,
        )
        b_anon = _legacy_trial(
            u_anon,
            offset_hours=6,
            status=Booking.Status.COMPLETED,
            reason=Booking.SettlementReason.COMPLETED,
        )

        # Dry run must leave database untouched
        dry_out = StringIO()
        call_command(
            "backfill_trial_claims", dry_run=True, stdout=dry_out, stderr=StringIO()
        )
        self.assertEqual(TrialClaim.objects.count(), 0)
        self.assertIn("[DRY RUN]", dry_out.getvalue())

        # First real run populates claims & links
        out_1 = StringIO()
        call_command("backfill_trial_claims", stdout=out_1, stderr=StringIO())
        self.assertEqual(TrialClaim.objects.count(), 4)

        claim_comp = TrialClaim.objects.get(
            tenant=self.tenant,
            canonical_email_hash=compute_canonical_email_hash(u_completed.email),
        )
        self.assertEqual(claim_comp.status, TrialClaim.Status.CONSUMED)
        b_comp.refresh_from_db()
        self.assertEqual(b_comp.trial_claim, claim_comp)
        self.assertTrue(b_comp.trial_claim_settled)

        claim_resched = TrialClaim.objects.get(
            tenant=self.tenant,
            canonical_email_hash=compute_canonical_email_hash(
                u_one_cancel_pending.email
            ),
        )
        self.assertEqual(claim_resched.timely_cancel_count, 1)
        self.assertEqual(claim_resched.status, TrialClaim.Status.ACTIVE_HOLD)
        b_resched_1.refresh_from_db()
        b_resched_pending.refresh_from_db()
        self.assertTrue(b_resched_1.trial_claim_settled)
        self.assertFalse(b_resched_pending.trial_claim_settled)

        claim_two = TrialClaim.objects.get(
            tenant=self.tenant,
            canonical_email_hash=compute_canonical_email_hash(u_two_cancels.email),
        )
        self.assertEqual(claim_two.timely_cancel_count, 2)
        self.assertEqual(claim_two.status, TrialClaim.Status.CONSUMED)
        b_two_1.refresh_from_db()
        b_two_2.refresh_from_db()
        self.assertTrue(b_two_1.trial_claim_settled)
        self.assertTrue(b_two_2.trial_claim_settled)

        claim_dec = TrialClaim.objects.get(
            tenant=self.tenant,
            canonical_email_hash=compute_canonical_email_hash(u_declined.email),
        )
        self.assertEqual(claim_dec.timely_cancel_count, 0)
        self.assertEqual(claim_dec.status, TrialClaim.Status.RELEASED)
        b_dec.refresh_from_db()
        self.assertTrue(b_dec.trial_claim_settled)

        b_anon.refresh_from_db()
        self.assertIsNone(b_anon.trial_claim)
        self.assertFalse(b_anon.trial_claim_settled)

        # Canonical alias of legacy completed user is now blocked
        alias_of_legacy = User.objects.create_user(
            username="bf_completed_alias",
            email="bfcompleted+alias@googlemail.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        self.assertFalse(is_trial_eligible(self.teacher, alias_of_legacy))

        # Second run must be completely idempotent (no duplicate increments)
        out_2 = StringIO()
        call_command("backfill_trial_claims", stdout=out_2, stderr=StringIO())
        self.assertIn(
            "created_claims=0, updated_claims=0, linked_bookings=0", out_2.getvalue()
        )
        claim_two.refresh_from_db()
        self.assertEqual(claim_two.timely_cancel_count, 2)
