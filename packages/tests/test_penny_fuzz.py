import random
from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold
from packages.models import PackageOffer, StudentPackage
from packages.services import cancel_student_package
from wallet.models import LedgerEntry
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
    settle_booking,
    waive_penalty,
)


class PennyRoundingFuzzTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_fuzz",
            email="teacher_fuzz@example.com",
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
            username="student_fuzz",
            email="student_fuzz@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("2000.00"),
            idempotency_key="fuzz-seed-2000",
            reference_id="fuzz_2000",
            description="Seed $2000.00",
        )
        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

        self.tz = ZoneInfo(self.teacher_user.timezone)
        # Open every weekday 08:00-20:00 so arbitrary future slots are available
        for weekday in range(7):
            RegularAvailability.objects.create(
                teacher=self.teacher,
                day_of_week=weekday,
                start_time=time(8, 0),
                end_time=time(20, 0),
            )
        self.slot_counter = 0

    def _next_slot(self):
        day_offset = 2 + (self.slot_counter // 10)
        hour_offset = 8 + (self.slot_counter % 10)
        self.slot_counter += 1
        target_day = timezone.localdate() + timedelta(days=day_offset)
        return timezone.datetime.combine(
            target_day, time(hour_offset, 0), tzinfo=self.tz
        )

    def test_randomized_credit_holds_cancellations_and_completions_zero_drift(self):
        cases = [
            (3, Decimal("50.00"), 101, False),
            (5, Decimal("90.01"), 202, False),
            (7, Decimal("100.00"), 303, True),
            (11, Decimal("37.99"), 404, False),
            (20, Decimal("199.95"), 505, False),
        ]
        now = timezone.now()

        for idx, (total_credits, total_paid, seed, test_mid_cancel) in enumerate(cases):
            rng = random.Random(seed)
            pkg = StudentPackage.objects.create(
                tenant=self.tenant,
                student=self.student,
                teacher=self.teacher,
                source_offer=self.offer_50,
                title=f"Fuzz Pack {idx}",
                duration_minutes=50,
                total_credits=total_credits,
                total_paid=total_paid,
                regular_unit_price_snapshot=Decimal("20.00"),
                expires_at=now + timedelta(days=90),
            )
            lock_package_funds(
                self.wallet,
                total_paid,
                idempotency_key=f"fuzz-lock:{pkg.id}",
                description=f"Fuzz lock {pkg.id}",
            )
            self.wallet.refresh_from_db()

            open_bookings: list[Booking] = []
            for _ in range(total_credits * 4):
                pkg.refresh_from_db()
                if pkg.status != StudentPackage.Status.ACTIVE:
                    break

                actions = []
                if pkg.available_credits > 0:
                    actions.append("book")
                if open_bookings:
                    actions.extend(["complete", "release"])
                if not actions:
                    break

                choice = rng.choice(actions)
                if choice == "book":
                    b = create_booking_with_hold(
                        teacher=self.teacher,
                        student=self.student,
                        start_at=self._next_slot(),
                        lesson_option="regular_50",
                        student_package_id=pkg.id,
                        now=now,
                    )
                    open_bookings.append(b)
                elif choice == "release":
                    pos = rng.randrange(len(open_bookings))
                    b = open_bookings.pop(pos)
                    b.status = Booking.Status.CANCELLED
                    b.save(update_fields=["status"])
                    settle_booking(
                        tenant=self.tenant,
                        booking=b,
                        action="release",
                        actor=self.student,
                        reason=Booking.SettlementReason.STUDENT_CANCELLED,
                        now=now,
                    )
                else:
                    pos = rng.randrange(len(open_bookings))
                    b = open_bookings.pop(pos)
                    # Occasionally exercise LATE_CANCEL + waive_penalty
                    if rng.random() < 0.25:
                        b.status = Booking.Status.CANCELLED
                        b.save(update_fields=["status"])
                        settle_booking(
                            tenant=self.tenant,
                            booking=b,
                            action="consume",
                            actor=self.teacher_user,
                            reason=Booking.SettlementReason.LATE_CANCEL,
                            now=now,
                        )
                        waive_penalty(
                            tenant=self.tenant,
                            booking=b,
                            teacher_user=self.teacher_user,
                            reason="Fuzz waiver",
                            now=now,
                        )
                    else:
                        b.status = Booking.Status.COMPLETED
                        b.save(update_fields=["status"])
                        settle_booking(
                            tenant=self.tenant,
                            booking=b,
                            action="consume",
                            actor=self.teacher_user,
                            reason=Booking.SettlementReason.COMPLETED,
                            now=now,
                        )

            # Drain remaining bookings/credits
            if test_mid_cancel:
                while open_bookings:
                    b = open_bookings.pop(0)
                    b.status = Booking.Status.CANCELLED
                    b.save(update_fields=["status"])
                    settle_booking(
                        tenant=self.tenant,
                        booking=b,
                        action="release",
                        actor=self.student,
                        reason=Booking.SettlementReason.STUDENT_CANCELLED,
                        now=now,
                    )
                pkg.refresh_from_db()
                if pkg.status == StudentPackage.Status.ACTIVE:
                    cancel_student_package(
                        tenant=self.tenant,
                        package=pkg,
                        student=self.student,
                        now=now,
                    )
            else:
                for b in open_bookings:
                    b.status = Booking.Status.COMPLETED
                    b.save(update_fields=["status"])
                    settle_booking(
                        tenant=self.tenant,
                        booking=b,
                        action="consume",
                        actor=self.teacher_user,
                        reason=Booking.SettlementReason.COMPLETED,
                        now=now,
                    )
                pkg.refresh_from_db()
                while pkg.available_credits > 0:
                    b = create_booking_with_hold(
                        teacher=self.teacher,
                        student=self.student,
                        start_at=self._next_slot(),
                        lesson_option="regular_50",
                        student_package_id=pkg.id,
                        now=now,
                    )
                    b.status = Booking.Status.COMPLETED
                    b.save(update_fields=["status"])
                    settle_booking(
                        tenant=self.tenant,
                        booking=b,
                        action="consume",
                        actor=self.teacher_user,
                        reason=Booking.SettlementReason.COMPLETED,
                        now=now,
                    )
                    pkg.refresh_from_db()

            pkg.refresh_from_db()
            cumulative = (
                pkg.recognized_amount
                + pkg.clawback_consumed_amount
                + pkg.refunded_amount
                + pkg.forfeited_amount
            )
            self.assertEqual(cumulative, total_paid)
            self.assertEqual(pkg.remaining_value, Decimal("0.00"))
            self.assertEqual(pkg.reserved_credits, 0)
            self.assertEqual(pkg.reserved_amount, Decimal("0.00"))

        self.assertEqual(
            LedgerEntry.objects.filter(amount__lte=Decimal("0.00")).count(),
            0,
        )
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])
