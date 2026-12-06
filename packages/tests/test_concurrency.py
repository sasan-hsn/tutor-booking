from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold
from packages.exceptions import (
    InsufficientPackageCreditsError,
    PackageCancellationError,
)
from packages.models import PackageOffer, StudentPackage
from packages.services import cancel_student_package
from tutor_booking.tests.concurrency import run_concurrently
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
)


class PackageBookingConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_conc",
            email="teacher_pkg_conc@example.com",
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
            username="student_pkg_conc",
            email="student_pkg_conc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        TermsAcceptance.objects.create(
            user=self.student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="ConcurrencyTest",
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("200.00"),
            idempotency_key="conc-seed-200",
            reference_id="conc_200",
            description="Seed $200.00",
        )
        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

        self.tz = ZoneInfo(self.teacher_user.timezone)
        future_day = timezone.localdate() + timedelta(days=3)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        self.slot_1 = timezone.datetime.combine(future_day, time(10, 0), tzinfo=self.tz)
        self.slot_2 = timezone.datetime.combine(future_day, time(12, 0), tzinfo=self.tz)

    def test_parallel_double_booking_against_last_credit_only_one_succeeds(self):
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=self.offer_50,
            title="Last Credit Pack",
            duration_minutes=50,
            total_credits=2,
            total_paid=Decimal("36.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            used_credits=1,
            recognized_amount=Decimal("18.00"),
            expires_at=timezone.now() + timedelta(days=20),
        )
        lock_package_funds(
            self.wallet,
            Decimal("18.00"),
            idempotency_key=f"conc-last-credit:{pkg.id}",
            description="Conc lock",
        )

        def attempt_book(slot):
            return create_booking_with_hold(
                teacher=self.teacher,
                student=self.student,
                start_at=slot,
                lesson_option="regular_50",
                student_package_id=pkg.id,
            )

        results = run_concurrently(
            [
                lambda: attempt_book(self.slot_1),
                lambda: attempt_book(self.slot_2),
            ]
        )

        successes = [res for res, exc in results if exc is None]
        failures = [exc for res, exc in results if exc is not None]

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], InsufficientPackageCreditsError)

        pkg.refresh_from_db()
        self.assertEqual(pkg.reserved_credits, 1)
        self.assertEqual(pkg.available_credits, 0)
        self.assertEqual(Booking.objects.filter(student_package=pkg).count(), 1)
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_simultaneous_book_slot_vs_cancel_student_package_serializes_cleanly(self):
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=self.offer_50,
            title="Race Pack",
            duration_minutes=50,
            total_credits=3,
            total_paid=Decimal("54.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            expires_at=timezone.now() + timedelta(days=20),
        )
        lock_package_funds(
            self.wallet,
            Decimal("54.00"),
            idempotency_key=f"conc-race-cancel:{pkg.id}",
            description="Conc race lock",
        )
        book_url = reverse("booking:book_slot")

        def do_book_slot():
            client = Client()
            client.force_login(self.student)
            resp = client.post(
                book_url,
                {
                    "start_at": self.slot_1.isoformat(),
                    "lesson_option": "regular_50",
                    "student_package_id": str(pkg.id),
                },
            )
            return resp.status_code

        def do_cancel_pkg():
            return cancel_student_package(
                tenant=self.tenant,
                package=pkg,
                student=self.student,
            )

        results = run_concurrently([do_book_slot, do_cancel_pkg])
        book_status, book_exc = results[0]
        cancel_res, cancel_exc = results[1]

        self.assertIsNone(book_exc)
        pkg.refresh_from_db()

        if cancel_exc is None:
            # cancel_student_package won -> CANCELLED_REFUNDED, book_slot aborted (400) with 0 Bookings
            self.assertEqual(book_status, 400)
            self.assertEqual(pkg.status, StudentPackage.Status.CANCELLED_REFUNDED)
            self.assertEqual(Booking.objects.filter(student_package=pkg).count(), 0)
            self.assertEqual(cancel_res.refund_amount, Decimal("54.00"))
        else:
            # book_slot won -> Booking created (200), cancel_student_package rejected (PackageCancellationError)
            self.assertEqual(book_status, 200)
            self.assertIsInstance(cancel_exc, PackageCancellationError)
            self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
            self.assertEqual(pkg.reserved_credits, 1)
            self.assertEqual(Booking.objects.filter(student_package=pkg).count(), 1)

        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])
