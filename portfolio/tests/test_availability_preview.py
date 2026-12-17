import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from booking.models import Booking, RegularAvailability


class AvailabilityPreviewTests(RoleTestCase):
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
        self.future_day = timezone.localdate() + timedelta(days=2)
        # 10:00-10:30 UTC fits 25 min only; 14:00-16:00 UTC fits both 25 min and 50 min
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(10, 0),
            end_time=time(10, 30),
        )
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(14, 0),
            end_time=time(16, 0),
        )

    def test_public_book_renders_tabs_slots_timezone_pill_and_defaults_to_trial(self):
        response = self.client.get(reverse("portfolio:availability_preview"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(reverse("portfolio:availability_preview"), "/book/")

        html = response.content.decode("utf-8")
        self.assertIn("Free Trial (25 min)", html)
        self.assertIn("25 min", html)
        self.assertIn("50 min", html)
        self.assertIn('data-lesson-option="trial"', html)
        self.assertIn('data-lesson-option="regular_25"', html)
        self.assertIn('data-lesson-option="regular_50"', html)
        self.assertIn("data-timezone-pill", html)
        self.assertIn('id="timezone-aliases-data"', html)
        self.assertIn('id="timezone-choices-data"', html)

        # Default trial (25m) includes both 10:00 and 14:00 slots in UTC
        self.assertIn("10:00", html)
        self.assertIn("14:00", html)
        self.assertEqual(response.context["selected_option"]["key"], "trial")

    def test_book_normalizes_legacy_tz_alias_and_renders_slots_in_visitor_timezone(
        self,
    ):
        # 14:00 UTC = 21:00 Asia/Ho_Chi_Minh (UTC+7); 10:00 UTC = 17:00 Asia/Ho_Chi_Minh
        response = self.client.get(
            reverse("portfolio:availability_preview"),
            {"tz": "Asia/Saigon", "lesson_option": "regular_50"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["viewer_timezone"], "Asia/Ho_Chi_Minh")
        self.assertEqual(response.context["selected_option"]["key"], "regular_50")

        html = response.content.decode("utf-8")
        self.assertIn("Asia/Ho_Chi_Minh", html)
        # 10:00 UTC (30-min window) cannot fit 50 min -> 17:00 absent; 14:00 UTC -> 21:00 present
        self.assertNotIn("17:00", html)
        self.assertIn("21:00", html)

    def test_book_defaults_to_regular_50_and_hides_trial_tab_when_trial_disabled(self):
        self.teacher.offers_trial = False
        self.teacher.save(update_fields=["offers_trial"])

        response = self.client.get(
            reverse("portfolio:availability_preview"),
            {"lesson_option": "trial"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_option"]["key"], "regular_50")
        html = response.content.decode("utf-8")
        self.assertNotIn('data-lesson-option="trial"', html)
        self.assertIn('data-lesson-option="regular_25"', html)
        self.assertIn('data-lesson-option="regular_50"', html)

    def test_book_slot_links_route_to_signup_preserving_option_week_and_start_at(self):
        response = self.client.get(
            reverse("portfolio:availability_preview"),
            {"tz": "Asia/Taipei", "lesson_option": "trial"},
        )
        self.assertEqual(response.status_code, 200)

        # Find the slot matching 10:00 UTC on self.future_day
        expected_start_at = datetime.combine(
            self.future_day, time(10, 0), tzinfo=ZoneInfo("UTC")
        )
        expected_taipei_date = expected_start_at.astimezone(
            ZoneInfo("Asia/Taipei")
        ).date()
        today_taipei = timezone.localtime(
            timezone.now(), ZoneInfo("Asia/Taipei")
        ).date()
        expected_week_start = today_taipei + timedelta(
            days=7 * ((expected_taipei_date - today_taipei).days // 7)
        )

        # Inspect rendered slot link href
        slots = [
            slot
            for day_info in response.context["week_data"]
            for slot in day_info["slots"]
        ]
        matching = next(
            (s for s in slots if s["start_at"] == expected_start_at),
            None,
        )
        self.assertIsNotNone(matching)

        parsed_signup = urlparse(matching["signup_url"])
        self.assertEqual(parsed_signup.path, reverse("accounts:student_signup"))
        signup_qs = parse_qs(parsed_signup.query)
        self.assertNotIn("tz", signup_qs)
        next_target = signup_qs["next"][0]
        parsed_next = urlparse(next_target)
        self.assertEqual(parsed_next.path, reverse("booking:student_booking"))
        next_qs = parse_qs(parsed_next.query)
        self.assertEqual(next_qs["lesson_option"], ["trial"])
        self.assertEqual(next_qs["week_start"], [expected_week_start.isoformat()])
        self.assertEqual(
            datetime.fromisoformat(next_qs["start_at"][0]), expected_start_at
        )

        # Also check the link is rendered in the HTML
        self.assertContains(response, matching["signup_url"].replace("&", "&amp;"))

    def test_book_excludes_booked_slots_and_supports_week_ajax_endpoint(self):
        booked_start = datetime.combine(
            self.future_day, time(14, 0), tzinfo=ZoneInfo("UTC")
        )
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=booked_start,
            end_at=booked_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.CONFIRMED,
            price=Decimal("0.00"),
        )

        ajax_url = reverse("portfolio:availability_preview_week_ajax")
        resp = self.client.get(
            ajax_url,
            {
                "week_start": self.future_day.isoformat(),
                "lesson_option": "regular_25",
                "tz": "Asia/Tokyo",
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["week_start"], self.future_day.isoformat())
        self.assertEqual(data["viewer_timezone"], "Asia/Tokyo")
        self.assertEqual(data["lesson_option"], "regular_25")
        self.assertEqual(data["duration_minutes"], 25)
        # 14:00 UTC (23:00 Tokyo) is booked; 14:30 UTC (23:30 Tokyo) is open
        self.assertNotIn("23:00", data["html"])
        self.assertIn("23:30", data["html"])
        self.assertIn(reverse("accounts:student_signup"), data["html"])

        hrefs = re.findall(r'href="([^"]+)"', data["html"])
        self.assertTrue(len(hrefs) >= 2)
        for href in hrefs:
            unescaped = href.replace("&amp;", "&")
            parsed_signup = urlparse(unescaped)
            self.assertEqual(parsed_signup.path, reverse("accounts:student_signup"))
            next_qs = parse_qs(urlparse(parse_qs(parsed_signup.query)["next"][0]).query)
            self.assertEqual(next_qs["lesson_option"], ["regular_25"])
            self.assertEqual(next_qs["week_start"], [self.future_day.isoformat()])
            self.assertTrue(next_qs.get("start_at"))

        today_tokyo = timezone.localtime(timezone.now(), ZoneInfo("Asia/Tokyo")).date()
        clamped_resp = self.client.get(
            ajax_url,
            {
                "week_start": (today_tokyo - timedelta(days=7)).isoformat(),
                "lesson_option": "regular_25",
                "tz": "Asia/Tokyo",
            },
        )
        self.assertEqual(clamped_resp.status_code, 200)
        self.assertEqual(clamped_resp.json()["week_start"], today_tokyo.isoformat())

    def test_authenticated_student_redirects_from_book_to_student_booking(self):
        resp = self.student_client.get(reverse("portfolio:availability_preview"))
        self.assertRedirects(resp, reverse("booking:student_booking"))

        target_start = datetime.combine(
            self.future_day, time(10, 0), tzinfo=ZoneInfo("UTC")
        ).isoformat()
        resp_params = self.student_client.get(
            reverse("portfolio:availability_preview"),
            {
                "lesson_option": "regular_25",
                "week_start": self.future_day.isoformat(),
                "start_at": target_start,
            },
        )
        self.assertEqual(resp_params.status_code, 302)
        parsed = urlparse(resp_params["Location"])
        self.assertEqual(parsed.path, reverse("booking:student_booking"))
        qs = parse_qs(parsed.query)
        self.assertEqual(qs["lesson_option"], ["regular_25"])
        self.assertEqual(qs["week_start"], [self.future_day.isoformat()])
        self.assertEqual(qs["start_at"], [target_start])

    def test_authenticated_teacher_can_preview_book_without_signup_links(self):
        resp = self.teacher_client.get(reverse("portfolio:availability_preview"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Teacher Preview", html)
        self.assertNotIn(reverse("accounts:student_signup"), html)
