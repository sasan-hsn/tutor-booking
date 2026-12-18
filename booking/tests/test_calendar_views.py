from datetime import datetime, time, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.tests.base import RoleTestCase
from booking.models import Booking, RegularAvailability


class StudentCalendarViewTests(RoleTestCase):
    def test_student_calendar_renders_viewer_timezone_pill_and_unique_filter_arrow_id(
        self,
    ):
        self.student_user.timezone = "Asia/Tehran"
        self.student_user.save(update_fields=["timezone"])

        response = self.student_client.get(reverse("booking:student_calendar"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["viewer_timezone"], "Asia/Tehran")
        self.assertContains(response, "Asia/Tehran")
        self.assertContains(response, 'id="status-filter-arrow"')
        self.assertNotContains(response, 'id="student-filter-arrow"')

    def test_student_calendar_single_toolbar_today_button_and_in_dispute_label(self):
        response = self.student_client.get(reverse("booking:student_calendar"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn('class="student-calendar-header"', html)
        self.assertIn('id="calendarPrevBtn"', html)
        self.assertIn('id="calendarMonthLabel"', html)
        self.assertIn('id="calendarNextBtn"', html)
        self.assertIn('id="calendarTodayBtn"', html)
        self.assertIn("Today", html)
        self.assertIn("In Dispute", html)
        self.assertNotIn("Disputing", html)
        self.assertIn("today_year", response.context)
        self.assertIn("today_month", response.context)
        self.assertIn("is_current_month_view", response.context)
        self.assertTrue(response.context["is_current_month_view"])

    def test_student_calendar_cells_hide_teacher_name_and_highlight_live_now(self):
        self.student_user.timezone = "UTC"
        self.student_user.save(update_fields=["timezone"])
        self.teacher_user.first_name = "Maryam"
        self.teacher_user.last_name = "Feiz"
        self.teacher_user.save(update_fields=["first_name", "last_name"])

        now = timezone.now()
        live_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_user.teacher_profile,
            start_at=now - timedelta(minutes=15),
            end_at=now + timedelta(minutes=35),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )
        # Keep upcoming booking in the same month (either +2 days or -2 days if near month end)
        day_offset = 2 if (now + timedelta(days=2)).month == now.month else -2
        other_start = (now + timedelta(days=day_offset)).replace(
            hour=14, minute=0, second=0, microsecond=0
        )
        other_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher_user.teacher_profile,
            start_at=other_start,
            end_at=other_start + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.CONFIRMED,
        )

        response = self.student_client.get(reverse("booking:student_calendar"))
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.context["show_teacher_name"], False)
        html = response.content.decode("utf-8")

        grid_start = html.index('id="calendar-grid-container"')
        grid_html = html[grid_start:]
        self.assertNotIn("Maryam Feiz", grid_html)
        self.assertIn("· 50m", grid_html)
        self.assertIn("· 25m", grid_html)
        self.assertIn(f'data-booking-id="{live_booking.id}"', grid_html)
        self.assertIn('data-is-live="true"', grid_html)
        self.assertIn("calendar-live-badge", grid_html)
        self.assertIn("calendar-mobile-dots", grid_html)
        self.assertIn('id="mobileCalendarAgenda"', grid_html)
        self.assertIn(f'data-booking-id="{other_booking.id}"', grid_html)

    def test_student_calendar_ajax_returns_grid_with_navigation_metadata(self):
        url = reverse("booking:student_calendar_ajax")
        response = self.student_client.get(url, {"year": 2027, "month": 1})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn('data-month-label="January 2027"', html)
        self.assertIn("data-prev-url=", html)
        self.assertIn("data-next-url=", html)
        self.assertIn("data-today-url=", html)
        self.assertNotIn('class="booking-week-nav"', html)


class TeacherCalendarEventsViewTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_teacher_calendar_events_requires_teacher_role(self):
        url = reverse("booking:teacher_calendar_events")
        response = self.student_client.get(url)
        self.assertIn(response.status_code, (302, 403))

    def test_teacher_calendar_context_uses_user_id_and_timezone(self):
        self.teacher_user.timezone = "Asia/Tehran"
        self.teacher_user.save(update_fields=["timezone"])
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 10, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 10, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )

        response = self.teacher_client.get(reverse("booking:teacher_calendar"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["viewer_timezone"], "Asia/Tehran")
        self.assertIn("teacher_now_iso", response.context)
        self.assertContains(response, "Asia/Tehran")
        self.assertContains(response, f'value="{self.student_user.id}"')
        self.assertContains(response, 'id="status-filter-arrow"')

    def test_teacher_calendar_lessons_with_picker_excludes_staff_and_uses_user_id(self):
        self.student_user.first_name = "Nadia"
        self.student_user.last_name = "Khoury"
        self.student_user.email = "nadia.khoury@example.com"
        self.student_user.save(update_fields=["first_name", "last_name", "email"])

        staff_student = User.objects.create_user(
            username="cal_staff_student",
            email="cal.staff@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_staff=True,
        )
        super_student = User.objects.create_user(
            username="cal_super_student",
            email="cal.super@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_superuser=True,
        )
        inactive_student = User.objects.create_user(
            username="cal_inactive_student",
            email="cal.inactive@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_active=False,
        )

        for idx, st in enumerate(
            (self.student_user, staff_student, super_student, inactive_student), start=1
        ):
            Booking.objects.create(
                student=st,
                teacher=self.teacher,
                start_at=datetime(2026, 12, 7, 8 + idx, 0, tzinfo=dt_timezone.utc),
                end_at=datetime(2026, 12, 7, 8 + idx, 50, tzinfo=dt_timezone.utc),
                lesson_type=Booking.LessonType.REGULAR,
                duration_minutes=50,
                status=Booking.Status.CONFIRMED,
            )

        response = self.teacher_client.get(reverse("booking:teacher_calendar"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "js/student_picker.js")
        self.assertContains(response, 'data-student-picker="multi"')
        self.assertContains(response, "nadia.khoury@example.com")
        self.assertContains(response, f'value="{self.student_user.id}"')

        picker_user_ids = {sp.user_id for sp in response.context["students"]}
        self.assertEqual(picker_user_ids, {self.student_user.id})
        self.assertNotContains(response, "cal.staff@example.com")
        self.assertNotContains(response, "cal.super@example.com")
        self.assertNotContains(response, "cal.inactive@example.com")

    def test_events_positive_half_hour_offset_midnight_boundaries_and_availability(
        self,
    ):
        self.teacher_user.timezone = "Asia/Tehran"  # UTC+03:30
        self.teacher_user.save(update_fields=["timezone"])
        self.teacher_user.is_email_verified = True
        self.teacher_user.save(update_fields=["is_email_verified"])

        # 2026-12-07 is a Monday (weekday=0)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=0,
            start_time=time(9, 0),
            end_time=time(12, 0),
        )

        # Booking 1: 2026-12-06 20:55 UTC = 2026-12-07 00:25 +03:30 (just after local midnight)
        b_after = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 6, 20, 55, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 6, 21, 45, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )
        # Booking 2: 2026-12-06 20:00 UTC to 20:50 UTC = 23:30 Dec 6 to 00:20 Dec 7 +03:30 (spans midnight)
        b_span = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 6, 20, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 6, 20, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.PENDING,
        )
        # Booking 3: 2026-12-07 21:00 UTC = 2026-12-08 00:30 +03:30 (belongs to Dec 8, outside [Dec 7, Dec 8))
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 21, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 21, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )

        url = reverse("booking:teacher_calendar_events")
        response = self.teacher_client.get(
            url, {"start": "2026-12-07T00:00:00Z", "end": "2026-12-08T00:00:00Z"}
        )
        self.assertEqual(response.status_code, 200)
        events = response.json()

        booking_events = {
            e["extendedProps"]["bookingId"]: e
            for e in events
            if e.get("display") != "background"
        }
        self.assertEqual(set(booking_events.keys()), {b_after.id, b_span.id})
        self.assertEqual(booking_events[b_after.id]["start"], "2026-12-07T00:25:00")
        self.assertEqual(booking_events[b_after.id]["end"], "2026-12-07T01:15:00")
        self.assertEqual(booking_events[b_span.id]["start"], "2026-12-06T23:30:00")
        self.assertEqual(booking_events[b_span.id]["end"], "2026-12-07T00:20:00")

        bg_events = [e for e in events if e.get("display") == "background"]
        self.assertEqual(len(bg_events), 1)
        self.assertEqual(bg_events[0]["start"], "2026-12-07T09:00:00")
        self.assertEqual(bg_events[0]["end"], "2026-12-07T12:00:00")

    def test_events_negative_offset_midnight_boundaries(self):
        self.teacher_user.timezone = "America/New_York"  # UTC-05:00 in December
        self.teacher_user.save(update_fields=["timezone"])

        # 2026-12-07 04:00 UTC to 04:50 UTC = 2026-12-06 23:00 to 23:50 EST (outside Dec 7)
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 4, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 4, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )
        # 2026-12-08 04:30 UTC to 05:20 UTC = 2026-12-07 23:30 to Dec 8 00:20 EST (inside Dec 7)
        b_ny_late = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 8, 4, 30, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 8, 5, 20, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )

        url = reverse("booking:teacher_calendar_events")
        response = self.teacher_client.get(
            url, {"start": "2026-12-07T00:00:00Z", "end": "2026-12-08T00:00:00Z"}
        )
        self.assertEqual(response.status_code, 200)
        events = response.json()
        booking_ids = [
            e["extendedProps"]["bookingId"]
            for e in events
            if e.get("display") != "background"
        ]
        self.assertEqual(booking_ids, [b_ny_late.id])
        self.assertEqual(events[0]["start"], "2026-12-07T23:30:00")

    def test_events_filter_by_status_and_student_user_id(self):
        self.teacher_user.timezone = "UTC"
        self.teacher_user.save(update_fields=["timezone"])

        other_student = User.objects.create_user(
            username="other_student",
            email="other@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )

        b1 = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 10, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 10, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 12, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 12, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CANCELLED,
        )
        Booking.objects.create(
            student=other_student,
            teacher=self.teacher,
            start_at=datetime(2026, 12, 7, 14, 0, tzinfo=dt_timezone.utc),
            end_at=datetime(2026, 12, 7, 14, 50, tzinfo=dt_timezone.utc),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
        )

        url = reverse("booking:teacher_calendar_events")
        response = self.teacher_client.get(
            url,
            {
                "start": "2026-12-07T00:00:00Z",
                "end": "2026-12-08T00:00:00Z",
                "statuses": "confirmed",
                "students": str(self.student_user.id),
            },
        )
        self.assertEqual(response.status_code, 200)
        events = response.json()
        self.assertEqual([e["extendedProps"]["bookingId"] for e in events], [b1.id])

    def test_teacher_calendar_uses_in_dispute_label_and_short_search_placeholder(self):
        response = self.teacher_client.get(reverse("booking:teacher_calendar"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn('class="teacher-calendar-header"', html)
        self.assertIn('id="teacherMobileCalendarAgenda"', html)
        self.assertIn('id="showAvailabilityCheckbox"', html)
        self.assertIn("Show availability", html)
        self.assertIn('class="availability-swatch"', html)
        self.assertIn("In Dispute", html)
        self.assertNotIn("Disputing", html)
        self.assertIn('placeholder="Search students..."', html)
        self.assertNotIn("Search name, username, or email...", html)

    def test_teacher_calendar_events_include_agenda_metadata(self):
        self.teacher_user.timezone = "UTC"
        self.teacher_user.save(update_fields=["timezone"])
        now = timezone.now()
        live_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now - timedelta(minutes=10),
            end_at=now + timedelta(minutes=40),
            lesson_type=Booking.LessonType.TRIAL,
            duration_minutes=25,
            status=Booking.Status.CONFIRMED,
        )
        disputing_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.DISPUTING,
        )
        start_str = (now - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
        end_str = (now + timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
        resp = self.teacher_client.get(
            reverse("booking:teacher_calendar_events"),
            {"start": start_str, "end": end_str, "show_availability": "0"},
        )
        self.assertEqual(resp.status_code, 200)
        by_id = {e["extendedProps"]["bookingId"]: e for e in resp.json()}
        self.assertTrue(by_id[live_booking.id]["extendedProps"]["isLive"])
        self.assertEqual(
            by_id[live_booking.id]["extendedProps"]["statusLabel"], "Confirmed"
        )
        self.assertEqual(
            by_id[live_booking.id]["extendedProps"]["lessonTypeLabel"], "Trial Lesson"
        )
        self.assertFalse(by_id[disputing_booking.id]["extendedProps"]["isLive"])
        self.assertEqual(
            by_id[disputing_booking.id]["extendedProps"]["statusLabel"], "In Dispute"
        )

    def test_events_respect_show_availability_parameter(self):
        self.teacher_user.timezone = "UTC"
        self.teacher_user.save(update_fields=["timezone"])
        # 2026-12-07 is Monday (weekday=0)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=0,
            start_time=time(9, 0),
            end_time=time(12, 0),
        )
        url = reverse("booking:teacher_calendar_events")

        default_resp = self.teacher_client.get(
            url, {"start": "2026-12-07T00:00:00Z", "end": "2026-12-08T00:00:00Z"}
        )
        self.assertEqual(default_resp.status_code, 200)
        self.assertEqual(
            len([e for e in default_resp.json() if e.get("display") == "background"]),
            1,
        )

        hidden_resp = self.teacher_client.get(
            url,
            {
                "start": "2026-12-07T00:00:00Z",
                "end": "2026-12-08T00:00:00Z",
                "show_availability": "0",
            },
        )
        self.assertEqual(hidden_resp.status_code, 200)
        self.assertEqual(hidden_resp.json(), [])

    def test_calendar_css_removes_hacks_separates_pending_expired_and_polishes_teacher_events(
        self,
    ):
        css_path = Path(settings.BASE_DIR) / "static" / "css" / "style.css"
        css = css_path.read_text(encoding="utf-8")

        # No absolute toolbar hack or 560px mobile overflow
        self.assertNotIn("padding-right: 175px", css)
        self.assertNotIn("min-width: 560px", css)

        # Student calendar single toolbar, live highlight, and mobile agenda styles
        self.assertIn(".student-calendar-header", css)
        self.assertIn(".teacher-calendar-header", css)
        self.assertIn(".availability-swatch", css)
        self.assertIn('.calendar-booking-row[data-is-live="true"]', css)
        self.assertIn(".calendar-mobile-dots", css)
        self.assertIn(".calendar-mobile-agenda", css)

        # Checkbox brand accent-color
        self.assertIn("accent-color: var(--brand-primary)", css)
        self.assertIn(".availability-checkbox", css)

        # Distinct Pending (#D97706 / --status-warning) vs Expired (muted gray --status-expired)
        self.assertIn("--status-warning: #D97706", css)
        self.assertIn("--status-expired: #9CA3AF", css)
        self.assertIn('.status-dot[data-status="expired"]', css)
        self.assertIn("background-color: var(--status-expired);", css)

        # Teacher FullCalendar contrast, uniform month heights, mobile dots, and non-clipped event time
        self.assertIn(".teacher-fullcalendar.fc .fc-availability-bg", css)
        self.assertIn("opacity: 1 !important;", css)
        self.assertIn("text-overflow: ellipsis;", css)
        self.assertIn(".fc-daygrid-day-frame", css)
        self.assertIn("min-height: 112px;", css)
        self.assertIn(".fc-dayGridMonth-view .fc-daygrid-event", css)
        self.assertIn(".fc-day-selected", css)
        self.assertIn(".fc-daygrid-more-link", css)
        self.assertIn(".fc-timeGridWeek-view > table.fc-scrollgrid", css)
        self.assertIn("min-width: 680px;", css)
        self.assertIn(".fc-timegrid-event .fc-event-main", css)

    def test_teacher_calendar_renders_availability_button_and_shared_schedule_modal(
        self,
    ):
        response = self.teacher_client.get(reverse("booking:teacher_calendar"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        header_start = html.index('class="teacher-calendar-header"')
        card_start = html.index('class="teacher-calendar-card"')
        header_html = html[header_start:card_start]

        self.assertIn('id="openAvailabilityBtn"', header_html)
        self.assertIn('data-bs-target="#scheduleModal"', header_html)
        self.assertIn("Availability", header_html)

        self.assertIn('id="scheduleModal"', html)
        self.assertIn('id="regularScheduleRows"', html)
        self.assertIn('id="overrideMiniCalendar"', html)
        self.assertIn('id="upcomingOverridesList"', html)

    def test_today_more_popover_has_opaque_surface_and_scoped_today_cell_rule(self):
        import re

        css_path = Path(settings.BASE_DIR) / "static" / "css" / "style.css"
        css = css_path.read_text(encoding="utf-8")

        # Unscoped .fc-day-today with !important must not exist (it matches .fc-more-popover.fc-day-today)
        self.assertIsNone(
            re.search(
                r"\.teacher-fullcalendar\.fc\s+\.fc-day-today\s*\{",
                css,
            ),
            "Unscoped .fc-day-today selector would turn today's .fc-more-popover translucent.",
        )

        # Today highlight must stay scoped to daygrid/timegrid cells
        self.assertIn(".teacher-fullcalendar.fc .fc-daygrid-day.fc-day-today", css)
        self.assertIn(".teacher-fullcalendar.fc .fc-timegrid-col.fc-day-today", css)

        # Explicit opaque popover, header, and body styling
        popover_match = re.search(
            r"\.teacher-fullcalendar\.fc\s+\.fc-more-popover\.fc-day-today\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(
            popover_match,
            "Expected explicit .fc-more-popover.fc-day-today rule enforcing opaque surface.",
        )
        self.assertIn("background-color: var(--bg-card)", popover_match.group(1))

        body_match = re.search(
            r"\.teacher-fullcalendar\.fc\s+\.fc-popover-body\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(body_match)
        self.assertIn("background-color: var(--bg-card)", body_match.group(1))

        header_match = re.search(
            r"\.teacher-fullcalendar\.fc\s+\.fc-popover-header\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(header_match)
        self.assertIn("background-color: var(--bg-subtle)", header_match.group(1))

        # Desktop card must not force overflow-x: auto (which computes overflow-y: auto and clips bottom-row popovers)
        card_match = re.search(
            r"\.teacher-calendar-card\s*\{([^}]*)\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(card_match)
        self.assertNotIn("overflow-x: auto", card_match.group(1))

        # Mobile dot rules must exclude events inside .fc-more-popover
        self.assertIn(
            ".teacher-fullcalendar.fc .fc-dayGridMonth-view .fc-daygrid-event:not(.fc-more-popover .fc-daygrid-event)",
            css,
        )
