from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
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
    is_trial_eligible,
    open_dispute,
    resolve_dispute,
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
