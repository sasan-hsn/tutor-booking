from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from booking.models import Booking, RegularAvailability
from packages.models import PackageOffer, StudentPackage


class StudentBookingFlowTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("40.00")
        cls.teacher.lesson_price_25 = Decimal("22.00")
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = Decimal("10.00")
        cls.teacher.trial_duration_minutes = 25
        cls.teacher.lesson_duration_minutes = 50
        cls.teacher.save()

    def setUp(self):
        super().setUp()
        self.tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=2)
        # 10:00 to 10:30 window: fits a 25m lesson (10:00-10:25), but NOT a 50m lesson (10:00-10:50)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(10, 0),
            end_time=time(10, 30),
        )
        # 14:00 to 16:00 window: fits both 25m and 50m lessons
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(14, 0),
            end_time=time(16, 0),
        )

    def test_first_time_student_booking_page_renders_three_options_with_trial_preselected(
        self,
    ):
        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)

        # Context assertions
        lesson_options = response.context["lesson_options"]
        self.assertEqual(len(lesson_options), 3)
        self.assertEqual(lesson_options[0]["key"], "trial")
        self.assertTrue(lesson_options[0]["is_selected"])
        self.assertEqual(lesson_options[1]["key"], "regular_25")
        self.assertFalse(lesson_options[1]["is_selected"])
        self.assertEqual(lesson_options[2]["key"], "regular_50")
        self.assertFalse(lesson_options[2]["is_selected"])

        # HTML assertions
        content = response.content.decode()
        self.assertIn('data-lesson-option="trial"', content)
        self.assertIn('data-lesson-option="regular_25"', content)
        self.assertIn('data-lesson-option="regular_50"', content)
        self.assertIn("Trial Lesson", content)
        self.assertIn("Regular Lesson (25m)", content)
        self.assertIn("Regular Lesson (50m)", content)
        self.assertIn("$10.00", content)
        self.assertIn("$22.00", content)
        self.assertIn("$40.00", content)

        # Confirmation modal markup contains required elements
        self.assertIn('id="confirmBookingModal"', content)
        self.assertIn('id="modalTeacherAvatar"', content)
        self.assertIn('id="modalTeacherName"', content)
        self.assertIn('id="modalLessonTypeBadge"', content)
        self.assertIn('id="modalLessonDuration"', content)
        self.assertIn('id="modalLessonPrice"', content)
        self.assertIn('id="modalLessonDate"', content)
        self.assertIn('id="modalLessonTime"', content)

    def test_returning_student_booking_page_hides_trial_and_preselects_regular_50(self):
        # Create prior completed booking
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now - timedelta(days=3),
            end_at=now - timedelta(days=3) + timedelta(minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.COMPLETED,
        )

        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)

        lesson_options = response.context["lesson_options"]
        self.assertEqual(len(lesson_options), 2)
        keys = [opt["key"] for opt in lesson_options]
        self.assertNotIn("trial", keys)
        self.assertEqual(keys, ["regular_25", "regular_50"])

        reg_50 = next(opt for opt in lesson_options if opt["key"] == "regular_50")
        self.assertTrue(reg_50["is_selected"])

        content = response.content.decode()
        self.assertNotIn('data-lesson-option="trial"', content)
        self.assertIn('data-lesson-option="regular_25"', content)
        self.assertIn('data-lesson-option="regular_50"', content)

    def test_teacher_not_offering_trial_hides_trial_for_first_time_student(self):
        self.teacher.offers_trial = False
        self.teacher.save()

        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)

        lesson_options = response.context["lesson_options"]
        self.assertEqual(len(lesson_options), 2)
        self.assertNotIn("trial", [opt["key"] for opt in lesson_options])

    def test_ajax_week_reload_with_25m_duration_includes_30m_window_slot(self):
        # 10:00 start fits 25m, but not 50m
        week_start = self.future_day - timedelta(days=self.future_day.weekday())
        response = self.student_client.get(
            reverse("booking:student_booking_week_ajax"),
            {"week_start": week_start.isoformat(), "duration": 25},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        html = data["html"]

        # 10:00 slot should be present for 25m
        self.assertIn("10:00", html)
        self.assertEqual(data.get("duration_minutes"), 25)

    def test_ajax_week_reload_with_50m_duration_excludes_30m_window_slot(self):
        # 10:00 start does NOT fit 50m (window ends at 10:30)
        week_start = self.future_day - timedelta(days=self.future_day.weekday())
        response = self.student_client.get(
            reverse("booking:student_booking_week_ajax"),
            {"week_start": week_start.isoformat(), "duration": 50},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        html = data["html"]

        # 10:00 slot cannot accommodate 50m inside the 10:00-10:30 window
        self.assertNotIn("10:00", html)
        # But 14:00 slot fits 50m
        self.assertIn("14:00", html)
        self.assertEqual(data.get("duration_minutes"), 50)

    def test_ajax_week_reload_with_lesson_option_param(self):
        week_start = self.future_day - timedelta(days=self.future_day.weekday())
        response = self.student_client.get(
            reverse("booking:student_booking_week_ajax"),
            {"week_start": week_start.isoformat(), "lesson_option": "regular_50"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data.get("duration_minutes"), 50)

    def test_student_booking_accepts_week_start_and_week_fallback_alias(self):
        today = timezone.localdate()
        next_week = today + timedelta(days=7)
        two_weeks = today + timedelta(days=14)

        resp_week_start = self.student_client.get(
            reverse("booking:student_booking"),
            {"week_start": next_week.isoformat()},
        )
        self.assertEqual(resp_week_start.status_code, 200)
        self.assertEqual(resp_week_start.context["week_start"], next_week)
        self.assertTrue(resp_week_start.context["is_future_week"])
        self.assertEqual(
            resp_week_start.context["viewer_timezone"], self.student_user.timezone
        )

        # Fallback alias ?week=YYYY-MM-DD
        resp_week_alias = self.student_client.get(
            reverse("booking:student_booking"),
            {"week": two_weeks.isoformat()},
        )
        self.assertEqual(resp_week_alias.status_code, 200)
        self.assertEqual(resp_week_alias.context["week_start"], two_weeks)
        self.assertTrue(resp_week_alias.context["is_future_week"])

        # week_start takes precedence over week
        resp_precedence = self.student_client.get(
            reverse("booking:student_booking"),
            {"week_start": next_week.isoformat(), "week": two_weeks.isoformat()},
        )
        self.assertEqual(resp_precedence.status_code, 200)
        self.assertEqual(resp_precedence.context["week_start"], next_week)

    def test_ajax_week_reload_returns_is_future_week_flag(self):
        today = timezone.localdate()
        next_week = today + timedelta(days=7)

        resp_current = self.student_client.get(
            reverse("booking:student_booking_week_ajax"),
            {"week_start": today.isoformat()},
        )
        self.assertEqual(resp_current.status_code, 200)
        self.assertFalse(resp_current.json()["is_future_week"])

        resp_future = self.student_client.get(
            reverse("booking:student_booking_week_ajax"),
            {"week_start": next_week.isoformat()},
        )
        self.assertEqual(resp_future.status_code, 200)
        self.assertTrue(resp_future.json()["is_future_week"])

    def test_booking_sources_data_exposes_prices_and_trial_coverage(self):
        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)
        sources = response.context["booking_sources_data"]
        self.assertEqual(sources["price_trial"], "10.00")
        self.assertEqual(sources["price_25"], "22.00")
        self.assertEqual(sources["price_50"], "40.00")
        self.assertIn("wallet_covers_trial", sources)
        self.assertIn("payments_enabled", sources)

    def test_booking_page_renders_compact_header_this_week_pill_and_terms_summary(self):
        today = timezone.localdate()
        next_week = today + timedelta(days=7)

        resp_current = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(resp_current.status_code, 200)
        html_current = resp_current.content.decode()
        self.assertIn("booking-tz-pill", html_current)
        self.assertIn(self.student_user.timezone, html_current)
        self.assertIn("New student", html_current)
        self.assertIn('id="weekResetBtn"', html_current)
        self.assertIn('id="modalLessonTimezone"', html_current)
        self.assertIn('id="modalAddFundsBtn"', html_current)
        self.assertIn("Quick Summary", html_current)
        self.assertNotIn("or payout requests", html_current)

        # Future week removes d-none from This week pill
        resp_future = self.student_client.get(
            reverse("booking:student_booking"),
            {"week_start": next_week.isoformat()},
        )
        self.assertEqual(resp_future.status_code, 200)
        html_future = resp_future.content.decode()
        self.assertIn('class="week-reset-pill "', html_future)

    def test_mobile_day_strip_and_empty_week_state_rendered_in_day_picker(self):
        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('id="mobileDayStrip"', html)
        self.assertIn('id="mobileEmptyWeekState"', html)
        self.assertIn('id="mobileCheckNextWeekBtn"', html)
        self.assertIn("Check Next Week", html)

    def test_multipack_credit_aggregation_badge_on_student_booking(self):
        tenant = Tenant.objects.get(teacher_profile=self.teacher)
        tenant.payments_enabled = True
        tenant.save(update_fields=["payments_enabled"])
        now = timezone.now()

        offer_50 = PackageOffer.objects.filter(
            tenant=tenant, duration_minutes=50
        ).first() or PackageOffer.objects.create(
            tenant=tenant,
            teacher=self.teacher,
            title="5x 50m Pack",
            duration_minutes=50,
            lesson_count=5,
            pricing_mode=PackageOffer.PricingMode.PERCENT_DISCOUNT,
            discount_percent=Decimal("10.00"),
            validity_days=60,
        )
        offer_25 = PackageOffer.objects.filter(
            tenant=tenant, duration_minutes=25
        ).first() or PackageOffer.objects.create(
            tenant=tenant,
            teacher=self.teacher,
            title="5x 25m Pack",
            duration_minutes=25,
            lesson_count=5,
            pricing_mode=PackageOffer.PricingMode.PERCENT_DISCOUNT,
            discount_percent=Decimal("10.00"),
            validity_days=None,
        )

        # Pack 1: 5 total, 2 used, 1 reserved (held by pending booking) -> 2 available credits
        StudentPackage.objects.create(
            tenant=tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=offer_50,
            title="5x 50m Pack",
            duration_minutes=50,
            total_credits=5,
            used_credits=2,
            reserved_credits=1,
            total_paid=Decimal("180.00"),
            regular_unit_price_snapshot=Decimal("40.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=now + timedelta(days=20),
        )
        # Pack 2: 10 total, 1 used, 0 reserved -> 9 available credits (2 + 9 = 11 total)
        StudentPackage.objects.create(
            tenant=tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=offer_50,
            title="10x 50m Pack",
            duration_minutes=50,
            total_credits=10,
            used_credits=1,
            reserved_credits=0,
            total_paid=Decimal("340.00"),
            regular_unit_price_snapshot=Decimal("40.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=now + timedelta(days=40),
        )
        # Expired 50m pack should be excluded
        StudentPackage.objects.create(
            tenant=tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=offer_50,
            title="Expired 50m Pack",
            duration_minutes=50,
            total_credits=3,
            used_credits=0,
            reserved_credits=0,
            total_paid=Decimal("100.00"),
            regular_unit_price_snapshot=Decimal("40.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=now - timedelta(days=1),
        )
        # Single 25m pack with 1 available credit should keep single-pack badge
        StudentPackage.objects.create(
            tenant=tenant,
            student=self.student_user,
            teacher=self.teacher,
            source_offer=offer_25,
            title="Single-Remaining 25m Pack",
            duration_minutes=25,
            total_credits=5,
            used_credits=4,
            reserved_credits=0,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("22.00"),
            status=StudentPackage.Status.ACTIVE,
            expires_at=None,
        )

        response = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(response.status_code, 200)

        options_by_key = {opt["key"]: opt for opt in response.context["lesson_options"]}
        self.assertEqual(
            options_by_key["regular_50"]["package_badge"],
            "11 credits left · 2 packs",
        )
        self.assertEqual(
            options_by_key["regular_25"]["package_badge"],
            "1 credit left · No expiration",
        )
        html = response.content.decode()
        self.assertIn("11 credits left · 2 packs", html)
        self.assertIn("1 credit left · No expiration", html)
