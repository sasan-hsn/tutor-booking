from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold
from packages.exceptions import (
    InsufficientPackageCreditsError,
    PackageBookingHorizonError,
    PackageExpiredError,
    StudentPackageNotFoundError,
)
from packages.models import PackageOffer, StudentPackage
from wallet.exceptions import InsufficientBalanceError
from wallet.models import LedgerEntry
from wallet.services import credit_wallet, get_or_create_wallet


class PackageBookingHoldTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_hold",
            email="teacher_pkg_hold@example.com",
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
            username="student_pkg_hold",
            email="student_pkg_hold@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("200.00"),
            idempotency_key="pkg-hold-seed-200",
            reference_id="seed_200",
            description="Seed $200.00",
        )

        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )
        self.offer_25 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=25,
            lesson_count=10,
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

    def _create_package(
        self,
        *,
        offer=None,
        duration_minutes=50,
        total_credits=3,
        total_paid=Decimal("50.00"),
        expires_at=None,
        grace_expires_at=None,
        status=StudentPackage.Status.ACTIVE,
        used_credits=0,
        reserved_credits=0,
        recognized_amount=Decimal("0.00"),
        reserved_amount=Decimal("0.00"),
    ) -> StudentPackage:
        from wallet.services import lock_package_funds

        target_offer = offer or (
            self.offer_50 if duration_minutes == 50 else self.offer_25
        )
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=target_offer,
            title=f"{total_credits}x {duration_minutes}m Pack",
            duration_minutes=duration_minutes,
            total_credits=total_credits,
            total_paid=total_paid,
            regular_unit_price_snapshot=(
                self.teacher.lesson_price
                if duration_minutes == 50
                else self.teacher.lesson_price_25
            ),
            used_credits=used_credits,
            reserved_credits=reserved_credits,
            recognized_amount=recognized_amount,
            reserved_amount=reserved_amount,
            status=status,
            expires_at=expires_at,
            grace_expires_at=grace_expires_at,
        )
        lock_package_funds(
            self.wallet,
            total_paid - recognized_amount,
            idempotency_key=f"test-lock:{pkg.id}",
            description=f"Test lock {pkg.id}",
        )
        self.wallet.refresh_from_db()
        return pkg

    def test_fefo_auto_selects_soonest_expiring_matching_package_and_supports_wallet_override(
        self,
    ):
        now = timezone.now()
        pkg_no_expiry = self._create_package(
            expires_at=None,
            total_credits=3,
            total_paid=Decimal("50.00"),
        )
        pkg_later = self._create_package(
            expires_at=now + timedelta(days=30),
            total_credits=3,
            total_paid=Decimal("50.00"),
        )
        pkg_sooner = self._create_package(
            expires_at=now + timedelta(days=10),
            total_credits=3,
            total_paid=Decimal("50.00"),
        )
        pkg_wrong_duration = self._create_package(
            duration_minutes=25,
            expires_at=now + timedelta(days=5),
            total_credits=3,
            total_paid=Decimal("30.00"),
        )

        # $50 / 3 = $16.66 floor for non-last credit
        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
        )

        self.assertEqual(booking.student_package_id, pkg_sooner.id)
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.RESERVED)
        self.assertEqual(booking.held_amount, Decimal("16.66"))

        pkg_sooner.refresh_from_db()
        self.assertEqual(pkg_sooner.reserved_credits, 1)
        self.assertEqual(pkg_sooner.reserved_amount, Decimal("16.66"))

        pkg_later.refresh_from_db()
        pkg_no_expiry.refresh_from_db()
        pkg_wrong_duration.refresh_from_db()
        self.assertEqual(pkg_later.reserved_credits, 0)
        self.assertEqual(pkg_no_expiry.reserved_credits, 0)
        self.assertEqual(pkg_wrong_duration.reserved_credits, 0)

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.reserved_balance, Decimal("0.00"))
        self.assertEqual(
            LedgerEntry.objects.filter(
                wallet=self.wallet, entry_type=LedgerEntry.EntryType.RESERVE
            ).count(),
            0,
        )

        # Explicit "wallet" override bypasses packages and reserves from available_balance
        booking_wallet = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_2,
            lesson_option="regular_50",
            student_package_id="wallet",
        )
        self.assertIsNone(booking_wallet.student_package_id)
        self.assertEqual(booking_wallet.held_amount, Decimal("20.00"))
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.reserved_balance, Decimal("20.00"))

    def test_fefo_tie_breaks_by_purchased_at_then_id(self):
        now = timezone.now()
        shared_expiry = now + timedelta(days=15)
        pkg_first = self._create_package(expires_at=shared_expiry)
        pkg_second = self._create_package(expires_at=shared_expiry)
        # Force deterministic purchased_at difference
        StudentPackage.objects.filter(pk=pkg_first.pk).update(
            purchased_at=now - timedelta(hours=2)
        )
        StudentPackage.objects.filter(pk=pkg_second.pk).update(
            purchased_at=now - timedelta(hours=1)
        )

        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
        )
        self.assertEqual(booking.student_package_id, pkg_first.id)

    def test_fefo_skips_out_of_horizon_package_and_falls_back_to_next_or_wallet(self):
        now = timezone.now()
        far_day = timezone.localdate() + timedelta(days=20)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=far_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        far_slot = timezone.datetime.combine(far_day, time(10, 0), tzinfo=self.tz)
        far_slot_2 = timezone.datetime.combine(far_day, time(12, 0), tzinfo=self.tz)

        # Expires in 3d -> horizon is +10d; far_slot is +20d -> ineligible
        pkg_short = self._create_package(expires_at=now + timedelta(days=3))
        # Expires in 25d -> horizon is +32d; eligible for far_slot
        pkg_long = self._create_package(expires_at=now + timedelta(days=25))

        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=far_slot,
            lesson_option="regular_50",
            now=now,
        )
        self.assertEqual(booking.student_package_id, pkg_long.id)

        # Now expire pkg_long's horizon too (only pkg_short remains),
        # FEFO skips pkg_short and falls back to Wallet cash
        pkg_long.expires_at = now + timedelta(days=4)
        pkg_long.save(update_fields=["expires_at"])

        booking_cash = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=far_slot_2,
            lesson_option="regular_50",
            now=now,
        )
        self.assertIsNone(booking_cash.student_package_id)
        self.assertEqual(booking_cash.held_amount, Decimal("20.00"))

        # Explicit selection of out-of-horizon pkg_short must raise PackageBookingHorizonError
        far_slot_3 = timezone.datetime.combine(far_day, time(14, 0), tzinfo=self.tz)
        with self.assertRaises(PackageBookingHorizonError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=far_slot_3,
                lesson_option="regular_50",
                student_package_id=pkg_short.id,
                now=now,
            )
        self.assertFalse(Booking.objects.filter(start_at=far_slot_3).exists())

    def test_grace_period_caps_booking_at_grace_expires_at_and_rejects_expired(self):
        now = timezone.now()
        pkg = self._create_package(
            expires_at=now - timedelta(days=1),
            grace_expires_at=now + timedelta(days=5),
            status=StudentPackage.Status.ACTIVE,
        )

        # slot_1 is +2d (within grace_expires_at +5d) -> succeeds
        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
            student_package_id=pkg.id,
            now=now,
        )
        self.assertEqual(booking.student_package_id, pkg.id)

        # Slot at +6d exceeds grace_expires_at (+5d) -> rejected
        beyond_grace_day = timezone.localdate() + timedelta(days=6)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=beyond_grace_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        beyond_slot = timezone.datetime.combine(
            beyond_grace_day, time(10, 0), tzinfo=self.tz
        )
        with self.assertRaises(PackageBookingHorizonError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=beyond_slot,
                lesson_option="regular_50",
                student_package_id=pkg.id,
                now=now,
            )

        # Once past grace_expires_at -> PackageExpiredError
        with self.assertRaises(PackageExpiredError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=beyond_slot,
                lesson_option="regular_50",
                student_package_id=pkg.id,
                now=now + timedelta(days=6),
            )

    def test_self_healing_penny_allocation_assigns_residual_on_last_open_credit(self):
        pkg = self._create_package(
            total_credits=3,
            total_paid=Decimal("50.00"),
            expires_at=timezone.now() + timedelta(days=30),
        )
        slot_3 = timezone.datetime.combine(self.future_day, time(14, 0), tzinfo=self.tz)

        b1 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_1,
            lesson_option="regular_50",
            student_package_id=pkg.id,
        )
        b2 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=self.slot_2,
            lesson_option="regular_50",
            student_package_id=pkg.id,
        )
        b3 = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot_3,
            lesson_option="regular_50",
            student_package_id=pkg.id,
        )

        self.assertEqual(b1.held_amount, Decimal("16.66"))
        self.assertEqual(b2.held_amount, Decimal("16.66"))
        self.assertEqual(b3.held_amount, Decimal("16.68"))
        self.assertEqual(
            b1.held_amount + b2.held_amount + b3.held_amount,
            Decimal("50.00"),
        )

        pkg.refresh_from_db()
        self.assertEqual(pkg.reserved_credits, 3)
        self.assertEqual(pkg.reserved_amount, Decimal("50.00"))
        self.assertEqual(pkg.available_credits, 0)

        # 4th booking fails cleanly with InsufficientPackageCreditsError
        slot_4 = timezone.datetime.combine(
            self.future_day, time(15, 30), tzinfo=self.tz
        )
        with self.assertRaises(InsufficientPackageCreditsError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=slot_4,
                lesson_option="regular_50",
                student_package_id=pkg.id,
            )

    def test_explicit_package_guards_ownership_duration_and_trial_exclusion(self):
        other_student = User.objects.create_user(
            username="other_student_pkg",
            email="other_student_pkg@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        pkg_25 = self._create_package(duration_minutes=25, total_paid=Decimal("30.00"))
        pkg_25.student = other_student
        pkg_25.save(update_fields=["student"])

        with self.assertRaises(StudentPackageNotFoundError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=self.slot_1,
                lesson_option="regular_25",
                student_package_id=pkg_25.id,
            )

        pkg_25.student = self.student
        pkg_25.save(update_fields=["student"])
        with self.assertRaises(ValidationError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=self.slot_1,
                lesson_option="regular_50",
                student_package_id=pkg_25.id,
            )

        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["offers_trial", "trial_price"])
        with self.assertRaises(ValidationError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=self.slot_1,
                lesson_option="trial",
                student_package_id=pkg_25.id,
            )

    def test_fefo_insufficient_wallet_fallback_raises_insufficient_balance(self):
        # Student has no eligible 50m packages and 0 available_balance
        pkg = self._create_package(
            total_paid=Decimal("200.00"),
            expires_at=timezone.now() + timedelta(days=1),
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.available_balance, Decimal("0.00"))

        far_day = timezone.localdate() + timedelta(days=20)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=far_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        far_slot = timezone.datetime.combine(far_day, time(10, 0), tzinfo=self.tz)
        with self.assertRaises(InsufficientBalanceError):
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=far_slot,
                lesson_option="regular_50",
            )
        pkg.refresh_from_db()
        self.assertEqual(pkg.reserved_credits, 0)

    def test_book_slot_view_accepts_student_package_id_and_returns_package_errors(self):
        from django.conf import settings

        TermsAcceptance.objects.create(
            user=self.student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="test",
        )
        pkg = self._create_package(
            expires_at=timezone.now() + timedelta(days=10),
            total_credits=3,
            total_paid=Decimal("50.00"),
        )
        client = Client()
        client.force_login(self.student)

        resp = client.post(
            reverse("booking:book_slot"),
            {
                "start_at": self.slot_1.isoformat(),
                "lesson_option": "regular_50",
                "student_package_id": str(pkg.id),
            },
        )
        self.assertEqual(resp.status_code, 200)
        booking = Booking.objects.get(pk=resp.json()["booking_id"])
        self.assertEqual(booking.student_package_id, pkg.id)
        self.assertEqual(booking.held_amount, Decimal("16.66"))

        # Out of horizon returns 400
        far_day = timezone.localdate() + timedelta(days=25)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=far_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        far_slot = timezone.datetime.combine(far_day, time(10, 0), tzinfo=self.tz)
        err_resp = client.post(
            reverse("booking:book_slot"),
            {
                "start_at": far_slot.isoformat(),
                "lesson_option": "regular_50",
                "student_package_id": str(pkg.id),
            },
        )
        self.assertEqual(err_resp.status_code, 400)
