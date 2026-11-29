from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from booking.models import Booking, RegularAvailability
from booking.services import create_booking_with_hold
from wallet.exceptions import InsufficientBalanceError
from wallet.models import LedgerEntry
from wallet.services import credit_wallet, get_or_create_wallet


class _Pr5cPostCutoverTestBase(TestCase):
    username_suffix = "enf"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username=f"teacher_pr5c_{self.username_suffix}",
            email=f"teacher_pr5c_{self.username_suffix}@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("25.00")
        self.teacher.lesson_price_25 = Decimal("15.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("0.00")
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.student_user = User.objects.create_user(
            username=f"student_pr5c_{self.username_suffix}",
            email=f"student_pr5c_{self.username_suffix}@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        self.slot_start = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.tz
        )


class PostCutoverBookingEnforcementTests(_Pr5cPostCutoverTestBase):
    username_suffix = "enf"

    def test_creating_unpaid_booking_post_cutover_raises_validation_error(self):
        with self.assertRaises(ValidationError):
            Booking.objects.create(
                student=self.student_user,
                teacher=self.teacher,
                start_at=self.slot_start,
                end_at=self.slot_start + timedelta(minutes=50),
                price=Decimal("25.00"),
                payment_status=Booking.PaymentStatus.UNPAID,
            )
        self.assertEqual(Booking.objects.count(), 0)

    def test_booking_clean_and_save_block_unpaid_when_payments_enabled(self):
        booking = Booking(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.slot_start,
            end_at=self.slot_start + timedelta(minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        with self.assertRaises(ValidationError):
            booking.clean()
        with self.assertRaises(ValidationError):
            booking.save()
        self.assertEqual(Booking.objects.count(), 0)

    def test_unpaid_booking_allowed_when_payments_disabled(self):
        self.tenant.payments_enabled = False
        self.tenant.save(update_fields=["payments_enabled"])

        booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.slot_start,
            end_at=self.slot_start + timedelta(minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.UNPAID,
        )
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.UNPAID)

    def test_zero_price_and_legacy_bookings_remain_allowed_post_cutover(self):
        free_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.slot_start,
            end_at=self.slot_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            price=Decimal("0.00"),
            payment_status=Booking.PaymentStatus.NOT_REQUIRED,
        )
        legacy_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.slot_start - timedelta(days=5),
            end_at=self.slot_start - timedelta(days=5) + timedelta(minutes=50),
            price=Decimal("25.00"),
            payment_status=Booking.PaymentStatus.LEGACY_EXTERNAL,
        )
        self.assertEqual(
            free_booking.payment_status, Booking.PaymentStatus.NOT_REQUIRED
        )
        self.assertEqual(
            legacy_booking.payment_status, Booking.PaymentStatus.LEGACY_EXTERNAL
        )

    def test_zero_balance_booking_raises_validation_error_with_exact_message(self):
        with self.assertRaises(ValidationError) as ctx:
            create_booking_with_hold(
                teacher=self.teacher,
                student=self.student_user,
                start_at=self.slot_start,
                lesson_option="regular_50",
            )
        self.assertIsInstance(ctx.exception, InsufficientBalanceError)
        self.assertEqual(str(ctx.exception), "Insufficient balance for booking hold")
        self.assertEqual(Booking.objects.count(), 0)
        self.assertEqual(
            LedgerEntry.objects.filter(
                entry_type=LedgerEntry.EntryType.RESERVE
            ).count(),
            0,
        )

    def test_funded_student_can_book_post_cutover_with_active_hold(self):
        wallet = get_or_create_wallet(self.tenant, self.student_user)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("50.00"),
            idempotency_key="pr5c-enf-seed-50",
            reference_id="pr5c_enf_seed",
            description="Seed balance",
        )

        booking = create_booking_with_hold(
            teacher=self.teacher,
            student=self.student_user,
            start_at=self.slot_start,
            lesson_option="regular_50",
        )
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.RESERVED)
        self.assertEqual(booking.held_amount, Decimal("25.00"))


class PostCutoverBookSlotHttpTests(_Pr5cPostCutoverTestBase):
    username_suffix = "http"

    def setUp(self):
        super().setUp()
        self.client.force_login(self.student_user)

    def test_book_slot_blocks_until_terms_accepted_and_returns_402_with_topup_url_on_zero_balance(
        self,
    ):
        book_url = reverse("booking:book_slot")
        unaccepted_resp = self.client.post(
            book_url,
            {"start_at": self.slot_start.isoformat(), "lesson_option": "regular_50"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(unaccepted_resp.status_code, 403)
        self.assertEqual(unaccepted_resp.json()["error"], "terms_not_accepted")

        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
            user_agent="TestSuite",
        )
        zero_bal_resp = self.client.post(
            book_url,
            {"start_at": self.slot_start.isoformat(), "lesson_option": "regular_50"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(zero_bal_resp.status_code, 402)
        payload = zero_bal_resp.json()
        self.assertEqual(payload["error"], "Insufficient balance for booking hold")
        self.assertEqual(payload["code"], "insufficient_balance")
        self.assertEqual(
            payload["topup_url"],
            f"{reverse('wallet:student_wallet')}?topup=1",
        )
