from datetime import datetime, time
from datetime import timezone as dt_timezone

from django.urls import reverse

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
