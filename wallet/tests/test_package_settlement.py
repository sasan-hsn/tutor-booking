from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold
from packages.models import PackageOffer, StudentPackage
from wallet.models import LedgerEntry
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
    settle_booking,
    waive_penalty,
)


class PackageSettlementAndWaiverTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_settle",
            email="teacher_pkg_settle@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.offers_trial = False
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.student = User.objects.create_user(
            username="student_pkg_settle",
            email="student_pkg_settle@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("200.00"),
            idempotency_key="pkg-settle-seed-200",
            reference_id="seed_200",
            description="Seed $200.00",
        )

        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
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

    def _create_package(
        self,
        *,
        total_credits=2,
        total_paid=Decimal("35.00"),
        expires_at=None,
    ) -> StudentPackage:
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=self.offer_50,
            title="Test Pack",
            duration_minutes=50,
            total_credits=total_credits,
            total_paid=total_paid,
            regular_unit_price_snapshot=self.teacher.lesson_price,
            expires_at=expires_at,
        )
        lock_package_funds(
            self.wallet,
            total_paid,
            idempotency_key=f"test-settle-lock:{pkg.id}",
            description=f"Test lock {pkg.id}",
        )
        self.wallet.refresh_from_db()
        return pkg

    def test_settle_booking_consume_transitions_active_and_expired_to_exhausted(self):
        now = timezone.now()
        pkg = self._create_package(
            total_credits=2,
            total_paid=Decimal("35.01"),
            expires_at=now + timedelta(days=10),
        )
        # Slot 1 gets $17.50, Slot 2 gets $17.51
        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_2,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        self.assertEqual(b1.held_amount, Decimal("17.50"))
        self.assertEqual(b2.held_amount, Decimal("17.51"))

        e1 = settle_booking(
            tenant=self.tenant,
            booking=b1,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.COMPLETED,
        )
        self.assertEqual(e1.entry_type, LedgerEntry.EntryType.PACKAGE_CONSUME)
        self.assertEqual(e1.amount, Decimal("17.50"))
        self.assertEqual(
            e1.idempotency_key,
            f"tenant:{self.tenant.id}:booking:{b1.id}:settle",
        )
        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg.used_credits, 1)
        self.assertEqual(pkg.reserved_credits, 1)
        self.assertEqual(pkg.recognized_amount, Decimal("17.50"))
        self.assertEqual(pkg.reserved_amount, Decimal("17.51"))

        # Simulate package expiring while b2 is still reserved -> final completion moves EXPIRED -> EXHAUSTED
        pkg.status = StudentPackage.Status.EXPIRED
        pkg.save(update_fields=["status"])

        e2 = settle_booking(
            tenant=self.tenant,
            booking=b2,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.COMPLETED,
        )
        self.assertEqual(e2.entry_type, LedgerEntry.EntryType.PACKAGE_CONSUME)
        self.assertEqual(e2.amount, Decimal("17.51"))

        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.EXHAUSTED)
        self.assertEqual(pkg.used_credits, 2)
        self.assertEqual(pkg.reserved_credits, 0)
        self.assertEqual(pkg.recognized_amount, Decimal("35.01"))
        self.assertEqual(pkg.reserved_amount, Decimal("0.00"))
        self.assertEqual(pkg.remaining_value, Decimal("0.00"))

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.package_balance, Decimal("0.00"))
        self.assertEqual(self.wallet.settled_balance, Decimal("164.99"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_release_restores_exact_held_amount_without_ledger_entry(self):
        now = timezone.now()
        pkg = self._create_package(
            total_credits=3,
            total_paid=Decimal("50.00"),
            expires_at=now + timedelta(days=20),
        )
        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_2,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        b3 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_3,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        # Out-of-order release of the residual-cent booking (b3 = $16.68)
        b3.status = Booking.Status.CANCELLED
        b3.save(update_fields=["status"])
        entry = settle_booking(
            tenant=self.tenant,
            booking=b3,
            action="release",
            actor=self.student,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            now=now,
        )
        self.assertIsNone(entry)
        self.assertEqual(
            LedgerEntry.objects.filter(
                entry_type=LedgerEntry.EntryType.PACKAGE_RELEASE
            ).count(),
            0,
        )

        pkg.refresh_from_db()
        self.assertEqual(pkg.reserved_credits, 2)
        self.assertEqual(pkg.reserved_amount, Decimal("33.32"))
        self.assertEqual(pkg.available_credits, 1)
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
        self.assertFalse(pkg.student_grace_used)
        self.assertIsNone(pkg.grace_expires_at)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.package_balance, Decimal("50.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

        # Consuming b1 & b2 leaves b1+b2=$33.32; rebooking the 3rd credit absorbs $16.68
        settle_booking(
            tenant=self.tenant,
            booking=b1,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.COMPLETED,
            now=now,
        )
        settle_booking(
            tenant=self.tenant,
            booking=b2,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.COMPLETED,
            now=now,
        )
        b3_rebook = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_3,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        self.assertEqual(b3_rebook.held_amount, Decimal("16.68"))

    def test_post_expiry_student_cancel_one_shot_grace_vs_teacher_fault_grace(self):
        t0 = timezone.now()
        pkg = self._create_package(
            total_credits=3,
            total_paid=Decimal("50.00"),
            expires_at=t0 + timedelta(days=5),
        )
        # Book two lessons before expiry
        day_7 = timezone.localdate() + timedelta(days=7)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=day_7.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        slot_a = timezone.datetime.combine(day_7, time(10, 0), tzinfo=self.tz)
        slot_b = timezone.datetime.combine(day_7, time(12, 0), tzinfo=self.tz)
        b_a = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_a,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=t0,
        )
        b_b = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_b,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=t0,
        )

        # Advance time past expires_at (t1 = t0 + 6d)
        t1 = t0 + timedelta(days=6)
        pkg.status = StudentPackage.Status.EXPIRED
        pkg.save(update_fields=["status"])

        # 1st post-expiry student cancel grants 7d grace and sets student_grace_used=True
        settle_booking(
            tenant=self.tenant,
            booking=b_a,
            action="release",
            actor=self.student,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            now=t1,
        )
        pkg.refresh_from_db()
        first_grace = t1 + timedelta(days=7)
        self.assertTrue(pkg.student_grace_used)
        self.assertEqual(pkg.grace_expires_at, first_grace)
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)

        # 2nd post-expiry student cancel 2 days later must NOT extend grace_expires_at
        t2 = t1 + timedelta(days=2)
        settle_booking(
            tenant=self.tenant,
            booking=b_b,
            action="release",
            actor=self.student,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            now=t2,
        )
        pkg.refresh_from_db()
        self.assertEqual(pkg.grace_expires_at, first_grace)
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)

        # Rebook inside grace window, then let grace expire and student-cancel -> stays EXPIRED
        day_10 = timezone.localdate() + timedelta(days=10)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=day_10.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        slot_c = timezone.datetime.combine(day_10, time(10, 0), tzinfo=self.tz)
        b_c = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_c,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=t2,
        )
        t3 = first_grace + timedelta(hours=1)
        b_c.status = Booking.Status.CANCELLED
        b_c.save(update_fields=["status"])
        settle_booking(
            tenant=self.tenant,
            booking=b_c,
            action="release",
            actor=self.student,
            reason=Booking.SettlementReason.STUDENT_CANCELLED,
            now=t3,
        )
        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.EXPIRED)
        self.assertEqual(pkg.grace_expires_at, first_grace)

        # Teacher-fault release (on another booking) DOES grant/extend grace even when student_grace_used=True
        pkg.status = StudentPackage.Status.ACTIVE
        pkg.grace_expires_at = t3 + timedelta(days=2)
        pkg.save(update_fields=["status", "grace_expires_at"])
        b_teacher_fault = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_c,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=t3,
        )
        t4 = t3 + timedelta(days=5)
        pkg.status = StudentPackage.Status.EXPIRED
        pkg.save(update_fields=["status"])
        b_teacher_fault.status = Booking.Status.CANCELLED
        b_teacher_fault.save(update_fields=["status"])
        settle_booking(
            tenant=self.tenant,
            booking=b_teacher_fault,
            action="release",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.NOT_HELD_TEACHER_FAULT,
            now=t4,
        )
        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg.grace_expires_at, t4 + timedelta(days=7))

    def test_waive_penalty_reactivates_exhausted_and_expired_independently_and_rejects_closed(
        self,
    ):
        t0 = timezone.now()
        # Case 1: EXHAUSTED (unexpired) -> ACTIVE without setting grace_expires_at
        pkg_exh = self._create_package(
            total_credits=2,
            total_paid=Decimal("35.00"),
            expires_at=t0 + timedelta(days=20),
        )
        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
            student_package_id=pkg_exh.id,
            now=t0,
        )
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_2,
            lesson_option="regular_50",
            student_package_id=pkg_exh.id,
            now=t0,
        )
        settle_booking(
            tenant=self.tenant,
            booking=b1,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.COMPLETED,
            now=t0,
        )
        settle_booking(
            tenant=self.tenant,
            booking=b2,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.LATE_CANCEL,
            now=t0,
        )
        pkg_exh.refresh_from_db()
        self.assertEqual(pkg_exh.status, StudentPackage.Status.EXHAUSTED)

        waiver_entry = waive_penalty(
            tenant=self.tenant,
            booking=b2,
            teacher_user=self.teacher_user,
            reason="Excused illness",
            now=t0,
        )
        self.assertEqual(waiver_entry.entry_type, LedgerEntry.EntryType.PACKAGE_WAIVER)
        self.assertEqual(waiver_entry.amount, Decimal("17.50"))
        self.assertEqual(
            waiver_entry.idempotency_key,
            f"tenant:{self.tenant.id}:booking:{b2.id}:waiver",
        )
        pkg_exh.refresh_from_db()
        self.assertEqual(pkg_exh.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg_exh.used_credits, 1)
        self.assertEqual(pkg_exh.recognized_amount, Decimal("17.50"))
        self.assertIsNone(pkg_exh.grace_expires_at)

        # Single-use idempotency key prevents double waiver
        with self.assertRaises(IntegrityError):
            waive_penalty(
                tenant=self.tenant,
                booking=b2,
                teacher_user=self.teacher_user,
                reason="Duplicate",
                now=t0,
            )

        # Case 2: EXPIRED (unused credit left) + past expires_at -> ACTIVE + 7d grace (without student_grace_used)
        pkg_exp = self._create_package(
            total_credits=2,
            total_paid=Decimal("35.00"),
            expires_at=t0 + timedelta(days=5),
        )
        b_exp = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_3,
            lesson_option="regular_50",
            student_package_id=pkg_exp.id,
            now=t0,
        )
        settle_booking(
            tenant=self.tenant,
            booking=b_exp,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.STUDENT_ABSENT,
            now=t0,
        )
        t_after = t0 + timedelta(days=10)
        pkg_exp.status = StudentPackage.Status.EXPIRED
        pkg_exp.save(update_fields=["status"])

        waive_penalty(
            tenant=self.tenant,
            booking=b_exp,
            teacher_user=self.teacher_user,
            reason="Technical outage",
            now=t_after,
        )
        pkg_exp.refresh_from_db()
        self.assertEqual(pkg_exp.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg_exp.grace_expires_at, t_after + timedelta(days=7))
        self.assertFalse(pkg_exp.student_grace_used)

        # Case 3: Rejects CANCELLED_REFUNDED and forfeited packages
        pkg_cancelled = self._create_package(
            total_credits=2,
            total_paid=Decimal("35.00"),
            expires_at=t0 + timedelta(days=10),
        )
        day_4 = timezone.localdate() + timedelta(days=4)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=day_4.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        slot_4 = timezone.datetime.combine(day_4, time(10, 0), tzinfo=self.tz)
        b_cxl = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_4,
            lesson_option="regular_50",
            student_package_id=pkg_cancelled.id,
            now=t0,
        )
        settle_booking(
            tenant=self.tenant,
            booking=b_cxl,
            action="consume",
            actor=self.teacher_user,
            reason=Booking.SettlementReason.LATE_CANCEL,
            now=t0,
        )
        pkg_cancelled.status = StudentPackage.Status.CANCELLED_REFUNDED
        pkg_cancelled.save(update_fields=["status"])
        with self.assertRaises(ValidationError):
            waive_penalty(
                tenant=self.tenant,
                booking=b_cxl,
                teacher_user=self.teacher_user,
                now=t0,
            )

        pkg_cancelled.status = StudentPackage.Status.EXPIRED
        pkg_cancelled.forfeited_at = t0
        pkg_cancelled.save(update_fields=["status", "forfeited_at"])
        with self.assertRaises(ValidationError):
            waive_penalty(
                tenant=self.tenant,
                booking=b_cxl,
                teacher_user=self.teacher_user,
                now=t0,
            )

        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])
