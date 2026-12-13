from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from booking.models import RegularAvailability, WeeklyOverride


class WeeklyOverrideViewTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.today = timezone.localdate()
        self.this_monday = self.today - timedelta(days=self.today.weekday())
        self.future_date = self.this_monday + timedelta(days=2)

    # --- teacher_weekly_override (GET) ---

    def test_default_week_is_current_week(self):
        response = self.teacher_client.get(reverse("booking:teacher_weekly_override"))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["week_start"], self.this_monday.isoformat())

    def test_week_start_param_navigates_to_requested_week(self):
        next_monday = self.this_monday + timedelta(days=7)
        response = self.teacher_client.get(
            reverse("booking:teacher_weekly_override"),
            {"week_start": next_monday.isoformat()},
        )
        data = response.json()
        self.assertEqual(data["week_start"], next_monday.isoformat())
        self.assertEqual(data["prev_week_start"], self.this_monday.isoformat())

    def test_invalid_week_start_falls_back_to_current_week(self):
        response = self.teacher_client.get(
            reverse("booking:teacher_weekly_override"),
            {"week_start": "not-a-date"},
        )
        data = response.json()
        self.assertEqual(data["week_start"], self.this_monday.isoformat())

    def test_past_days_marked_is_past(self):
        response = self.teacher_client.get(reverse("booking:teacher_weekly_override"))
        data = response.json()
        for day_str, day_data in data["days"].items():
            expected = date.fromisoformat(day_str) < self.today
            self.assertEqual(day_data["is_past"], expected)

    def test_regular_availability_appears_in_correct_day(self):
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_date.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        response = self.teacher_client.get(reverse("booking:teacher_weekly_override"))
        data = response.json()
        day_data = data["days"][self.future_date.isoformat()]
        self.assertEqual(
            day_data["regular_ranges"], [{"start": "09:00", "end": "17:00"}]
        )

    def test_active_override_appears_in_correct_day(self):
        override = WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=self.future_date,
            start_time=time(10, 0),
            end_time=time(12, 0),
            is_available=True,
        )
        response = self.teacher_client.get(reverse("booking:teacher_weekly_override"))
        data = response.json()
        day_data = data["days"][self.future_date.isoformat()]
        self.assertEqual(len(day_data["override_ranges"]), 1)
        self.assertEqual(day_data["override_ranges"][0]["id"], override.id)
        self.assertFalse(day_data["is_day_off"])
        self.assertIsNone(day_data["day_off_override_id"])

    def test_full_day_off_override_appears_in_day_and_upcoming_overrides(self):
        past_date = self.today - timedelta(days=10)
        later_date = self.today + timedelta(days=5)
        sooner_date = self.today + timedelta(days=2)

        WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=past_date,
            is_available=False,
        )
        custom_override = WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=later_date,
            start_time=time(14, 0),
            end_time=time(17, 0),
            is_available=True,
        )
        day_off_override = WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=sooner_date,
            is_available=False,
        )

        response = self.teacher_client.get(
            reverse("booking:teacher_weekly_override"),
            {
                "week_start": (
                    sooner_date - timedelta(days=sooner_date.weekday())
                ).isoformat()
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()

        day_data = data["days"][sooner_date.isoformat()]
        self.assertTrue(day_data["is_day_off"])
        self.assertEqual(day_data["day_off_override_id"], day_off_override.id)
        self.assertEqual(day_data["override_ranges"], [])

        upcoming = data["upcoming_overrides"]
        self.assertEqual(len(upcoming), 2)
        self.assertEqual(
            [item["id"] for item in upcoming],
            [day_off_override.id, custom_override.id],
        )
        self.assertFalse(upcoming[0]["is_available"])
        self.assertIsNone(upcoming[0]["start"])
        self.assertIsNone(upcoming[0]["end"])
        self.assertTrue(upcoming[1]["is_available"])
        self.assertEqual(upcoming[1]["start"], "14:00")
        self.assertEqual(upcoming[1]["end"], "17:00")

    # --- teacher_weekly_override_add ---

    def test_add_valid_override_creates_it(self):
        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": self.future_date.isoformat(),
                "start_time": "10:00",
                "end_time": "12:00",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(WeeklyOverride.objects.count(), 1)
        data = response.json()
        self.assertTrue(data["is_available"])
        self.assertEqual(data["count"], 1)

    def test_add_full_day_off_override_creates_unavailable_entry(self):
        target_date = self.today + timedelta(days=3)
        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["is_available"])
        self.assertIsNone(data["start"])
        self.assertIsNone(data["end"])
        override = WeeklyOverride.objects.get(id=data["id"])
        self.assertFalse(override.is_available)
        self.assertIsNone(override.start_time)
        self.assertIsNone(override.end_time)

    def test_add_date_range_override_expands_atomically_and_rolls_back_on_conflict(
        self,
    ):
        start_d = self.today + timedelta(days=4)
        end_d = start_d + timedelta(days=2)

        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "start_date": start_d.isoformat(),
                "end_date": end_d.isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["created"]), 3)
        self.assertEqual(
            WeeklyOverride.objects.filter(
                teacher=self.teacher,
                date__range=(start_d, end_d),
                is_available=False,
            ).count(),
            3,
        )

        # Overlapping range without replace_existing must roll back all days
        range2_start = end_d
        range2_end = end_d + timedelta(days=2)
        conflict_resp = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "start_date": range2_start.isoformat(),
                "end_date": range2_end.isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(conflict_resp.status_code, 400)
        self.assertEqual(WeeklyOverride.objects.count(), 3)

    def test_add_date_range_custom_hours_creates_entries_for_each_day(self):
        start_d = self.today + timedelta(days=10)
        end_d = start_d + timedelta(days=1)

        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "start_date": start_d.isoformat(),
                "end_date": end_d.isoformat(),
                "is_available": "true",
                "start_time": "09:00",
                "end_time": "12:00",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual(
            WeeklyOverride.objects.filter(
                teacher=self.teacher,
                date__range=(start_d, end_d),
                is_available=True,
            ).count(),
            2,
        )

    def test_add_full_day_off_with_replace_existing_replaces_custom_hours(self):
        target_date = self.today + timedelta(days=6)
        WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=target_date,
            start_time=time(10, 0),
            end_time=time(12, 0),
            is_available=True,
        )
        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "false",
                "replace_existing": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        entries = list(
            WeeklyOverride.objects.filter(teacher=self.teacher, date=target_date)
        )
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].is_available)

    def test_add_override_rejects_inverted_and_oversized_ranges(self):
        start_d = self.today + timedelta(days=5)
        inverted = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "start_date": start_d.isoformat(),
                "end_date": (start_d - timedelta(days=1)).isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(inverted.status_code, 400)

        oversized = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "start_date": start_d.isoformat(),
                "end_date": (start_d + timedelta(days=120)).isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(oversized.status_code, 400)

    def test_add_multi_interval_custom_hours_atomic_and_conflict_code(self):
        import json

        target_date = self.today + timedelta(days=8)
        # Overlapping second interval rolls back entire atomic batch
        bad_resp = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "true",
                "intervals": json.dumps(
                    [
                        {"start_time": "09:00", "end_time": "12:00"},
                        {"start_time": "11:00", "end_time": "14:00"},
                    ]
                ),
            },
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertEqual(
            WeeklyOverride.objects.filter(
                teacher=self.teacher, date=target_date
            ).count(),
            0,
        )

        # Valid multi-interval creates both atomically
        good_resp = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "true",
                "intervals": json.dumps(
                    [
                        {"start_time": "09:00", "end_time": "12:00"},
                        {"start_time": "14:00", "end_time": "17:00"},
                    ]
                ),
            },
        )
        self.assertEqual(good_resp.status_code, 200)
        self.assertEqual(good_resp.json()["count"], 2)

        # Subsequent full-day off without replace_existing returns typed conflict code
        conflict_resp = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(conflict_resp.status_code, 400)
        self.assertEqual(conflict_resp.json().get("code"), "override_conflict")

    def test_add_invalid_override_returns_400(self):
        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": self.future_date.isoformat(),
                "start_time": "14:00",
                "end_time": "10:00",  # end before start
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(WeeklyOverride.objects.count(), 0)

    def test_unverified_teacher_cannot_add_override(self):
        self.teacher_user.is_email_verified = False
        self.teacher_user.save()

        response = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": self.future_date.isoformat(),
                "start_time": "10:00",
                "end_time": "12:00",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(WeeklyOverride.objects.count(), 0)
        self.assertIn(
            "You must verify your email address", response.json().get("error", "")
        )

    # --- teacher_weekly_override_delete ---

    def test_delete_own_override_succeeds(self):
        override = WeeklyOverride.objects.create(
            teacher=self.teacher,
            date=self.future_date,
            start_time=time(10, 0),
            end_time=time(12, 0),
            is_available=True,
        )
        response = self.teacher_client.post(
            reverse(
                "booking:teacher_weekly_override_delete",
                kwargs={"override_id": override.id},
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(WeeklyOverride.objects.filter(id=override.id).exists())

    def test_delete_another_teachers_override_returns_404(self):
        from accounts.models import User

        other_teacher = User.objects.create_user(
            username="other_t3", password="x", role=User.Role.TEACHER
        )
        override = WeeklyOverride.objects.create(
            teacher=other_teacher.teacher_profile,
            date=self.future_date,
            start_time=time(10, 0),
            end_time=time(12, 0),
            is_available=True,
        )
        response = self.teacher_client.post(
            reverse(
                "booking:teacher_weekly_override_delete",
                kwargs={"override_id": override.id},
            )
        )
        self.assertEqual(response.status_code, 404)
        self.assertTrue(WeeklyOverride.objects.filter(id=override.id).exists())

    def test_full_day_off_override_blocks_student_booking_and_teacher_calendar(self):
        target_date = self.today + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=target_date.weekday(),
            start_time=time(10, 0),
            end_time=time(12, 0),
        )

        # Before override: student sees slot on /dashboard/student/booking/ and calendar shows availability
        before_page = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(before_page.status_code, 200)
        before_day_entry = next(
            d for d in before_page.context["week_data"] if d["day"] == target_date
        )
        self.assertGreater(len(before_day_entry["slots"]), 0)
        self.assertIn(
            f'data-start-at="{target_date.isoformat()}T',
            before_page.content.decode("utf-8"),
        )

        cal_params = {
            "start": target_date.isoformat(),
            "end": (target_date + timedelta(days=1)).isoformat(),
        }
        before_cal = self.teacher_client.get(
            reverse("booking:teacher_calendar_events"), cal_params
        )
        self.assertEqual(before_cal.status_code, 200)
        self.assertTrue(
            any(
                ev.get("extendedProps", {}).get("kind") == "availability"
                for ev in before_cal.json()
            )
        )

        # Teacher sets Unavailable all day via view
        add_resp = self.teacher_client.post(
            reverse("booking:teacher_weekly_override_add"),
            {
                "date": target_date.isoformat(),
                "is_available": "false",
            },
        )
        self.assertEqual(add_resp.status_code, 200)

        # After override: student booking page & AJAX week have zero slots for target_date
        after_page = self.student_client.get(reverse("booking:student_booking"))
        self.assertEqual(after_page.status_code, 200)
        after_week_data = after_page.context["week_data"]
        target_day_entry = next(d for d in after_week_data if d["day"] == target_date)
        self.assertEqual(target_day_entry["slots"], [])
        self.assertNotIn(
            f'data-start-at="{target_date.isoformat()}T',
            after_page.content.decode("utf-8"),
        )

        # Server-side book_slot also rejects booking on the blocked date
        tz = ZoneInfo(self.teacher_user.timezone)
        blocked_start = datetime.combine(target_date, time(10, 0), tzinfo=tz)
        book_resp = self.student_client.post(
            reverse("booking:book_slot"),
            {
                "start_at": blocked_start.isoformat(),
                "lesson_option": "regular_50",
            },
        )
        self.assertEqual(book_resp.status_code, 409)

        # Teacher Calendar availability highlight is removed for target_date
        after_cal = self.teacher_client.get(
            reverse("booking:teacher_calendar_events"), cal_params
        )
        self.assertEqual(after_cal.status_code, 200)
        self.assertFalse(
            any(
                ev.get("extendedProps", {}).get("kind") == "availability"
                for ev in after_cal.json()
            )
        )


class RegularScheduleViewTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_replace_id_atomically_updates_slot_and_rolls_back_on_error(self):
        slot1 = RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=RegularAvailability.DayOfWeek.MONDAY,
            start_time=time(9, 0),
            end_time=time(12, 0),
        )
        slot2 = RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=RegularAvailability.DayOfWeek.MONDAY,
            start_time=time(14, 0),
            end_time=time(17, 0),
        )

        # Invalid overlap with slot2 must fail 400 and keep slot1 intact
        bad_resp = self.teacher_client.post(
            reverse("booking:teacher_regular_schedule_add"),
            {
                "day_of_week": "0",
                "start_time": "09:00",
                "end_time": "15:00",
                "replace_id": str(slot1.id),
            },
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertTrue(RegularAvailability.objects.filter(id=slot1.id).exists())
        self.assertTrue(RegularAvailability.objects.filter(id=slot2.id).exists())

        # Valid edit replaces slot1 atomically
        good_resp = self.teacher_client.post(
            reverse("booking:teacher_regular_schedule_add"),
            {
                "day_of_week": "0",
                "start_time": "09:30",
                "end_time": "13:00",
                "replace_id": str(slot1.id),
            },
        )
        self.assertEqual(good_resp.status_code, 200)
        data = good_resp.json()
        self.assertEqual(data["start"], "09:30")
        self.assertEqual(data["end"], "13:00")
        self.assertFalse(RegularAvailability.objects.filter(id=slot1.id).exists())
        self.assertTrue(RegularAvailability.objects.filter(id=data["id"]).exists())

    def test_teacher_dashboard_renders_glass_schedule_and_override_ui(self):
        response = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        for expected_id in (
            'id="scheduleModal"',
            'id="regularScheduleRows"',
            'id="regularScheduleError"',
            'id="overrideMiniCalendar"',
            'id="overrideCalGrid"',
            'id="overrideSelectionSummary"',
            'id="overrideModeUnavailable"',
            'id="overrideModeCustom"',
            'id="upcomingOverridesList"',
        ):
            self.assertIn(expected_id, html)

        for legacy_id in (
            'id="regularScheduleGrid"',
            'id="overrideScheduleGrid"',
            'id="dayEditPanel"',
            'id="overrideDayEditPanel"',
        ):
            self.assertNotIn(legacy_id, html)

        css = (Path(settings.BASE_DIR) / "static" / "css" / "style.css").read_text(
            encoding="utf-8"
        )
        self.assertIn(".schedule-glass-row", css)
        self.assertIn(".override-layout", css)
        self.assertIn(".override-mini-calendar", css)
        self.assertNotIn("#4ed2b7", css.lower())
        self.assertNotIn("#818cf8", css.lower())
