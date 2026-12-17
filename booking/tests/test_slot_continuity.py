import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlparse
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from booking.models import Booking, RegularAvailability

User = get_user_model()


class SlotContinuityAcrossVerificationTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("40.00")
        cls.teacher.lesson_price_25 = Decimal("22.00")
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = None
        cls.teacher.save()
        cls.teacher_user.timezone = "UTC"
        cls.teacher_user.save(update_fields=["timezone"])

    def setUp(self):
        super().setUp()
        cache.clear()
        self.future_day = timezone.localdate() + timedelta(days=9)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(10, 0),
            end_time=time(11, 0),
        )
        self.target_start = datetime.combine(
            self.future_day, time(10, 0), tzinfo=ZoneInfo("UTC")
        )
        today_utc = timezone.localdate()
        self.target_week_start = today_utc + timedelta(
            days=7 * ((self.future_day - today_utc).days // 7)
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_signup_from_slot_lands_on_slot_week_with_banner_and_cross_browser_verify_redirects_back(
        self,
    ):
        next_booking_url = (
            f"{reverse('booking:student_booking')}?"
            f"{urlencode({'lesson_option': 'trial', 'week_start': self.target_week_start.isoformat(), 'start_at': self.target_start.isoformat()})}"
        )

        # 1. Guest submits streamlined Sign Up with preserved next
        with self.captureOnCommitCallbacks(execute=True):
            signup_res = self.anon_client.post(
                f"{reverse('accounts:student_signup')}?{urlencode({'next': next_booking_url})}",
                {
                    "first_name": "Mei",
                    "last_name": "Lin",
                    "email": "mei.lin@example.com",
                    "password1": "ComplexPass123!",
                    "timezone": "UTC",
                    "next": next_booking_url,
                },
            )
        self.assertEqual(signup_res.status_code, 302)
        self.assertEqual(signup_res["Location"], next_booking_url)
        self.assertEqual(len(mail.outbox), 1)

        # 2. Unverified student arrives on student_booking with preserved slot week & banner
        booking_res = self.anon_client.get(next_booking_url)
        self.assertEqual(booking_res.status_code, 200)
        self.assertEqual(booking_res.context["week_start"], self.target_week_start)
        self.assertTrue(booking_res.context["preselected_slot_available"])
        self.assertEqual(
            datetime.fromisoformat(booking_res.context["preselected_start_at"]),
            self.target_start,
        )
        html = booking_res.content.decode("utf-8")
        self.assertIn("One step left: verify your email", html)
        self.assertIn("Resend link", html)
        self.assertIn(reverse("accounts:verification_status"), html)
        self.assertIn('data-is-email-verified="false"', html)

        # 3. Extract verification link from email and click it in a DIFFERENT browser/client
        verify_match = re.search(
            r"(/accounts/verify-email/[^\s\"']+)", mail.outbox[0].body
        )
        self.assertIsNotNone(verify_match)
        verify_path = verify_match.group(1)

        other_browser = self.client_class()
        get_verify = other_browser.get(verify_path)
        self.assertEqual(get_verify.status_code, 200)
        self.assertContains(get_verify, 'name="next"')

        parsed_verify = urlparse(verify_path)
        next_in_link = parse_qs(parsed_verify.query)["next"][0]
        post_verify = other_browser.post(parsed_verify.path, {"next": next_in_link})
        self.assertEqual(post_verify.status_code, 302)
        self.assertEqual(post_verify["Location"], next_booking_url)

        # 4. Following redirect loads student_booking verified with preselected slot ready
        after_verify = other_browser.get(post_verify["Location"])
        self.assertEqual(after_verify.status_code, 200)
        self.assertTrue(after_verify.context["is_email_verified"])
        self.assertTrue(after_verify.context["preselected_slot_available"])
        self.assertContains(after_verify, 'data-is-email-verified="true"')

    def test_student_booking_computes_slot_week_when_week_start_omitted(self):
        res = self.student_client.get(
            reverse("booking:student_booking"),
            {"lesson_option": "trial", "start_at": self.target_start.isoformat()},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["week_start"], self.target_week_start)
        self.assertTrue(res.context["preselected_slot_available"])

    def _book_target_slot_for_another_student(self, username="other_slot_taker"):
        other_student = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        return Booking.objects.create(
            student=other_student,
            teacher=self.teacher,
            start_at=self.target_start,
            end_at=self.target_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.CONFIRMED,
            price=Decimal("0.00"),
        )

    def test_student_booking_shows_unavailable_banner_when_preselected_slot_was_taken(
        self,
    ):
        self._book_target_slot_for_another_student()

        res = self.student_client.get(
            reverse("booking:student_booking"),
            {
                "lesson_option": "trial",
                "week_start": self.target_week_start.isoformat(),
                "start_at": self.target_start.isoformat(),
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["preselected_slot_available"])
        self.assertTrue(res.context["preselected_slot_unavailable"])
        self.assertContains(
            res, "That slot was just booked—pick another open time below"
        )

    def test_returning_ineligible_student_from_trial_link_keeps_start_at_and_falls_back_to_regular_25(
        self,
    ):
        past_start = timezone.now() - timedelta(days=3)
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=past_start,
            end_at=past_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.COMPLETED,
            price=Decimal("0.00"),
        )

        res = self.student_client.get(
            reverse("booking:student_booking"),
            {
                "lesson_option": "trial",
                "week_start": self.target_week_start.isoformat(),
                "start_at": self.target_start.isoformat(),
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["selected_option"]["key"], "regular_25")
        self.assertTrue(res.context["trial_ineligible_fallback"])
        self.assertTrue(res.context["preselected_slot_available"])
        self.assertEqual(
            datetime.fromisoformat(res.context["preselected_start_at"]),
            self.target_start,
        )
        html = res.content.decode("utf-8")
        self.assertIn('id="trialFallbackBanner"', html)
        self.assertIn("Regular Lesson (25m)", html)
        self.assertIn("We kept your selected time", html)
        self.assertIn('data-selected-lesson-option="regular_25"', html)

    def test_returning_ineligible_student_unavailable_trial_slot_shows_unavailable_banner_without_kept_copy(
        self,
    ):
        past_start = timezone.now() - timedelta(days=3)
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=past_start,
            end_at=past_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.COMPLETED,
            price=Decimal("0.00"),
        )
        self._book_target_slot_for_another_student(username="other_slot_taker_2")

        res = self.student_client.get(
            reverse("booking:student_booking"),
            {
                "lesson_option": "trial",
                "week_start": self.target_week_start.isoformat(),
                "start_at": self.target_start.isoformat(),
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context["selected_option"]["key"], "regular_25")
        self.assertTrue(res.context["trial_ineligible_fallback"])
        self.assertFalse(res.context["preselected_slot_available"])
        self.assertTrue(res.context["preselected_slot_unavailable"])
        html = res.content.decode("utf-8")
        self.assertIn('id="trialFallbackBanner"', html)
        self.assertIn("That slot was just booked—pick another open time below", html)
        self.assertNotIn("We kept your selected time", html)

    def test_successful_booking_renders_confirmation_banner_on_booking_and_dashboard_views(
        self,
    ):
        book_res = self.student_client.post(
            reverse("booking:book_slot"),
            {"start_at": self.target_start.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(book_res.status_code, 200)
        payload = book_res.json()
        self.assertTrue(payload["success"])
        self.assertEqual(
            payload["message"], "Booking request sent — awaiting tutor confirmation."
        )
        self.assertEqual(
            payload["pending_requests_url"],
            f"{reverse('booking:student_dashboard')}#pendingRequestsStrip",
        )

        # Clean /dashboard/student/booking/ load displays confirmation banner + Pending Requests CTA
        booking_page = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(booking_page.status_code, 200)
        self.assertContains(booking_page, 'id="dashboardFlashMessages"')
        self.assertContains(
            booking_page, "Booking request sent — awaiting tutor confirmation."
        )
        self.assertContains(
            booking_page,
            f'href="{reverse("booking:student_dashboard")}#pendingRequestsStrip"',
        )
        # Consumed message no longer renders on subsequent reload and no stale slot banner appears
        follow_up = self.student_client.get(reverse("booking:student_booking"))
        self.assertNotContains(
            follow_up, "Booking request sent — awaiting tutor confirmation."
        )
        self.assertNotContains(follow_up, 'id="slotUnavailableBanner"')

        # Student dashboard also renders the Django flash message banner above Pending Requests
        second_student = User.objects.create_user(
            username="second_verified_student",
            email="second_verified@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        second_client = self.client_class()
        second_client.force_login(second_student)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(14, 0),
            end_time=time(15, 0),
        )
        second_start = datetime.combine(
            self.future_day, time(14, 0), tzinfo=ZoneInfo("UTC")
        )
        second_book = second_client.post(
            reverse("booking:book_slot"),
            {"start_at": second_start.isoformat(), "lesson_option": "trial"},
        )
        self.assertEqual(second_book.status_code, 200)

        dashboard_page = second_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(dashboard_page.status_code, 200)
        self.assertContains(dashboard_page, 'id="dashboardFlashMessages"')
        self.assertContains(
            dashboard_page, "Booking request sent — awaiting tutor confirmation."
        )
        self.assertContains(dashboard_page, 'href="#pendingRequestsStrip"')
        self.assertContains(dashboard_page, 'id="pendingRequestsStrip"')

    def test_unverified_student_on_trial_booking_page_has_polling_and_preserved_trial_next(
        self,
    ):
        self.student_user.is_email_verified = False
        self.student_user.save(update_fields=["is_email_verified"])

        res = self.student_client.get(
            reverse("booking:student_booking"),
            {"lesson_option": "trial"},
        )
        self.assertEqual(res.status_code, 200)
        self.assertContains(
            res,
            f'data-verification-status-url="{reverse("accounts:verification_status")}"',
        )
        self.assertContains(res, 'id="verificationBannerTitle"')
        self.assertContains(res, "One step left: verify your email")
        self.assertContains(res, f'data-viewer-timezone="{self.student_user.timezone}"')
        next_qs = parse_qs(urlparse(res.context["current_booking_next_url"]).query)
        self.assertEqual(next_qs["lesson_option"], ["trial"])
        self.assertEqual(next_qs["week_start"], [res.context["week_start"].isoformat()])
