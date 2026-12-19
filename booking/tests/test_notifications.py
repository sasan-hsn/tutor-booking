import smtplib
from datetime import time, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import requests
from anymail.exceptions import AnymailAPIError
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from booking.models import Booking, RegularAvailability
from booking.notifications import (
    mark_booking_reminders_read,
    mark_booking_requests_read,
    notify_booking_cancelled,
    notify_booking_confirmed,
    notify_booking_declined,
    notify_booking_expired,
    notify_booking_requested,
    notify_cancellation_requested,
    notify_lesson_reminder_1h_student,
    notify_lesson_reminder_1h_teacher,
    notify_lesson_reminder_24h_student,
)
from booking.tasks import (
    safe_send_booking_cancelled_email,
    safe_send_booking_confirmed_email,
    safe_send_booking_declined_email,
    safe_send_cancellation_requested_email,
    send_booking_cancelled_student_email_task,
    send_booking_confirmed_student_email_task,
    send_booking_declined_student_email_task,
    send_booking_request_notifications,
    send_booking_request_student_email_task,
    send_booking_request_teacher_email_task,
    send_cancellation_requested_teacher_email_task,
)
from notifications.models import Notification


class BookingNotificationTasksTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 20
        cls.teacher.lesson_duration_minutes = 60
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = 5
        cls.teacher.trial_duration_minutes = 30
        cls.teacher.save()

        cls.teacher_user.email = "teacher@englishwithmary.ir"
        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.email = "student@example.com"
        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        self.teacher_tz = ZoneInfo(self.teacher_user.timezone)
        self.student_tz = ZoneInfo(self.student_user.timezone)

        # 2 days in the future at 14:00 UTC
        future_date = timezone.localdate() + timedelta(days=2)
        self.start_at = timezone.datetime.combine(
            future_date, time(14, 0), tzinfo=ZoneInfo("UTC")
        )
        self.end_at = self.start_at + timedelta(minutes=30)

        self.booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.start_at,
            end_at=self.end_at,
            lesson_type=Booking.LessonType.TRIAL,
            price=self.teacher.trial_price,
            status=Booking.Status.PENDING,
        )

    def test_send_booking_request_student_email_success(self):
        send_booking_request_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Request Received", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Check localized time in student's timezone (America/New_York = UTC-4 in summer / UTC-5 in winter)
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("John", email.body)
        self.assertIn("Mary Smith", email.body)
        self.assertIn("Trial Lesson", email.body)
        self.assertIn("pending", email.body.lower())

        # Check multipart HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("America/New_York", html_content)
        self.assertIn("John", html_content)
        self.assertIn("Mary Smith", html_content)
        self.assertIn("Trial Lesson", html_content)
        self.assertIn("Pending", html_content)

    def test_send_booking_request_teacher_email_success(self):
        send_booking_request_teacher_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["teacher@englishwithmary.ir"])
        self.assertIn("New Lesson Request from John Doe", email.subject)

        # Check localized time in teacher's timezone (Asia/Tehran = UTC+3:30)
        local_start = timezone.localtime(self.start_at, self.teacher_tz)
        local_end = timezone.localtime(self.end_at, self.teacher_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("Asia/Tehran", email.body)
        self.assertIn("John Doe", email.body)
        self.assertIn("student@example.com", email.body)
        self.assertIn("Trial Lesson", email.body)
        self.assertIn(reverse("booking:teacher_dashboard"), email.body)

        # Check multipart HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("Asia/Tehran", html_content)
        self.assertIn("John Doe", html_content)
        self.assertIn(reverse("booking:teacher_dashboard"), html_content)

    def test_student_email_uses_teacher_branding_and_headline(self):
        """Verify emails dynamically brand to any teacher without hardcoded names."""
        self.teacher_user.first_name = "Alex"
        self.teacher_user.last_name = "Taylor"
        self.teacher_user.save()
        self.teacher.headline = "Business English & Exam Prep Coach"
        self.teacher.save()

        send_booking_request_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertIn("Lesson Request Received – Alex Taylor", email.subject)
        self.assertIn("Alex Taylor", email.body)
        self.assertNotIn("English with Mary", email.body)
        self.assertNotIn("English by Mary", email.body)

        html_content = email.alternatives[0][0]
        self.assertIn("Alex Taylor", html_content)
        self.assertIn("Business English &amp; Exam Prep Coach", html_content)
        self.assertNotIn("English with Mary", html_content)
        self.assertNotIn("English by Mary", html_content)

    def test_missing_student_email_skips_silently(self):
        self.student_user.email = ""
        self.student_user.save()

        send_booking_request_student_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_missing_teacher_email_skips_silently(self):
        self.teacher_user.email = ""
        self.teacher_user.save()
        self.teacher.contact_email = ""
        self.teacher.save()

        send_booking_request_teacher_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_teacher_contact_email_fallback(self):
        self.teacher_user.email = ""
        self.teacher_user.save()
        self.teacher.contact_email = "contact@englishwithmary.ir"
        self.teacher.save()

        send_booking_request_teacher_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["contact@englishwithmary.ir"])

    def test_nonexistent_booking_id_skips_silently(self):
        send_booking_request_student_email_task(999999)
        send_booking_request_teacher_email_task(999999)
        self.assertEqual(len(mail.outbox), 0)

    def test_task_retries_on_transient_email_exception(self):
        with patch(
            "booking.emails.send_booking_request_student_email",
            side_effect=smtplib.SMTPException("SMTP error"),
        ):
            with self.assertRaises(Exception):
                send_booking_request_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_task_retries_on_transient_anymail_api_error(self):
        resp = requests.Response()
        resp.status_code = 429
        resp.reason = "Too Many Requests"
        err = AnymailAPIError("Rate limit exceeded", response=resp, status_code=429)
        with patch(
            "booking.emails.send_booking_request_student_email", side_effect=err
        ):
            with self.assertRaises(Exception):
                send_booking_request_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_task_retries_on_requests_exception(self):
        with patch(
            "booking.emails.send_booking_request_student_email",
            side_effect=requests.exceptions.ConnectionError("Connection timed out"),
        ):
            with self.assertRaises(Exception):
                send_booking_request_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_task_does_not_retry_on_non_transient_anymail_error(self):
        resp = requests.Response()
        resp.status_code = 401
        resp.reason = "Unauthorized"
        err = AnymailAPIError("Invalid API Key", response=resp, status_code=401)
        with patch(
            "booking.emails.send_booking_request_student_email", side_effect=err
        ):
            with self.assertRaises(AnymailAPIError):
                send_booking_request_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_task_does_not_retry_on_non_transient_exception(self):
        with patch(
            "booking.emails.send_booking_request_student_email",
            side_effect=ValueError("Programming error"),
        ):
            with self.assertRaises(ValueError):
                send_booking_request_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_safe_notification_helpers_never_raise_on_task_delay_failure(self):
        with patch(
            "booking.tasks.send_booking_request_student_email_task.delay",
            side_effect=ConnectionError("Redis down"),
        ):
            with patch(
                "booking.tasks.send_booking_request_teacher_email_task.delay",
                side_effect=ConnectionError("Redis down"),
            ):
                # None of these should raise
                send_booking_request_notifications(self.booking.id)

        with patch(
            "booking.tasks.send_booking_confirmed_student_email_task.delay",
            side_effect=ConnectionError("Redis down"),
        ):
            safe_send_booking_confirmed_email(self.booking.id)

        with patch(
            "booking.tasks.send_booking_declined_student_email_task.delay",
            side_effect=ConnectionError("Redis down"),
        ):
            safe_send_booking_declined_email(self.booking.id)

        with patch(
            "booking.tasks.send_booking_cancelled_student_email_task.delay",
            side_effect=ConnectionError("Redis down"),
        ):
            safe_send_booking_cancelled_email(self.booking.id)

        with patch(
            "booking.tasks.send_cancellation_requested_teacher_email_task.delay",
            side_effect=ConnectionError("Redis down"),
        ):
            safe_send_cancellation_requested_email(self.booking.id)

    def test_send_booking_confirmed_student_email_with_meeting_link(self):
        self.teacher.meeting_link = "https://meet.google.com/abc-defg-hij"
        self.teacher.save()

        send_booking_confirmed_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Confirmed", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Check localized time in student's timezone (America/New_York)
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("John", email.body)
        self.assertIn("Mary Smith", email.body)
        self.assertIn("Trial Lesson", email.body)
        self.assertIn("https://meet.google.com/abc-defg-hij", email.body)

        # Check HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("America/New_York", html_content)
        self.assertIn("https://meet.google.com/abc-defg-hij", html_content)
        self.assertIn("Join Lesson", html_content)

        # Check .ics attachment
        self.assertEqual(len(email.attachments), 1)
        filename, ics_content, mime = email.attachments[0]
        self.assertTrue(filename.endswith(".ics"))
        self.assertEqual(mime, "text/calendar")

        # Check RFC 5545 compliance & structure
        self.assertIn("BEGIN:VCALENDAR", ics_content)
        self.assertIn("VERSION:2.0", ics_content)
        self.assertIn("METHOD:PUBLISH", ics_content)
        self.assertIn("BEGIN:VEVENT", ics_content)
        self.assertIn("STATUS:CONFIRMED", ics_content)

        # UTC timestamps ending in Z
        utc_start_str = self.start_at.astimezone(dt_timezone.utc).strftime(
            "%Y%m%dT%H%M%SZ"
        )
        utc_end_str = self.end_at.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.assertIn(f"DTSTART:{utc_start_str}", ics_content)
        self.assertIn(f"DTEND:{utc_end_str}", ics_content)
        self.assertIn("DTSTAMP:", ics_content)
        self.assertIn("Z", ics_content)

        # Summary, Description, Location
        self.assertIn("SUMMARY:Trial Lesson with Mary Smith", ics_content)
        self.assertIn("DESCRIPTION:", ics_content)
        self.assertIn("LOCATION:https://meet.google.com/abc-defg-hij", ics_content)
        self.assertIn(f"UID:booking-{self.booking.id}@", ics_content)
        self.assertIn("END:VEVENT", ics_content)
        self.assertIn("END:VCALENDAR", ics_content)

        # CRLF line endings
        self.assertIn("\r\n", ics_content)

    def test_send_booking_confirmed_student_email_without_meeting_link(self):
        self.teacher.meeting_link = ""
        self.teacher.save()

        send_booking_confirmed_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Confirmed", email.subject)

        # Fallback guidance when meeting link is not configured
        self.assertIn("share the meeting link with you prior to the lesson", email.body)
        html_content = email.alternatives[0][0]
        self.assertIn(
            "share the meeting link with you prior to the lesson", html_content
        )
        self.assertNotIn('href=""', html_content)

        # .ics attachment present and handles empty location gracefully
        self.assertEqual(len(email.attachments), 1)
        filename, ics_content, mime = email.attachments[0]
        self.assertTrue(filename.endswith(".ics"))
        self.assertNotIn("LOCATION:http", ics_content)

    def test_send_booking_confirmed_uses_dynamic_teacher_branding(self):
        """Verify confirmed email dynamically brands to any teacher name and headline."""
        self.teacher_user.first_name = "Sarah"
        self.teacher_user.last_name = "Connor"
        self.teacher_user.save()
        self.teacher.headline = "IELTS & Advanced Pronunciation Coach"
        self.teacher.meeting_link = "https://zoom.us/j/123456789"
        self.teacher.save()

        send_booking_confirmed_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertIn("Lesson Confirmed – Sarah Connor", email.subject)
        self.assertIn("Sarah Connor", email.body)
        self.assertNotIn("English with Mary", email.body)
        self.assertNotIn("English by Mary", email.body)

        html_content = email.alternatives[0][0]
        self.assertIn("Sarah Connor", html_content)
        self.assertIn("IELTS &amp; Advanced Pronunciation Coach", html_content)
        self.assertNotIn("English with Mary", html_content)
        self.assertNotIn("English by Mary", html_content)

        # .ics check
        filename, ics_content, _ = email.attachments[0]
        self.assertIn("SUMMARY:Trial Lesson with Sarah Connor", ics_content)
        self.assertIn("LOCATION:https://zoom.us/j/123456789", ics_content)

    def test_ics_line_folding_and_special_character_escaping(self):
        """Verify RFC 5545 line folding and text escaping for long descriptions/URLs."""
        from booking.emails import _escape_ics_text, _fold_ics_line

        # Escaping
        raw = r"Special chars: \ backslash, ; semicolon, , comma, and " + "\nnewline"
        escaped = _escape_ics_text(raw)
        self.assertIn(r"\\", escaped)
        self.assertIn(r"\;", escaped)
        self.assertIn(r"\,", escaped)
        self.assertIn(r"\n", escaped)

        # Folding
        long_line = "DESCRIPTION:" + "A" * 100
        folded = _fold_ics_line(long_line)
        lines = folded.split("\r\n")
        self.assertGreater(len(lines), 1)
        for line in lines:
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        # Unfolded content must match original
        unfolded = folded.replace("\r\n ", "")
        self.assertEqual(unfolded, long_line)

    def test_send_booking_confirmed_missing_student_email_skips(self):
        self.student_user.email = ""
        self.student_user.save()

        send_booking_confirmed_student_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_booking_confirmed_nonexistent_booking_skips(self):
        send_booking_confirmed_student_email_task(999999)
        self.assertEqual(len(mail.outbox), 0)

    def test_confirmed_task_retries_on_transient_error(self):
        with patch(
            "booking.emails.send_booking_confirmed_student_email",
            side_effect=smtplib.SMTPException("SMTP error"),
        ):
            with self.assertRaises(Exception):
                send_booking_confirmed_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    def test_confirmed_task_does_not_retry_on_non_transient_error(self):
        with patch(
            "booking.emails.send_booking_confirmed_student_email",
            side_effect=ValueError("Programming error"),
        ):
            with self.assertRaises(ValueError):
                send_booking_confirmed_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    # --- Declined student notification task tests ---

    def test_send_booking_declined_student_email_success(self):
        self.booking.status = Booking.Status.CANCELLED
        self.booking.save()

        send_booking_declined_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Request Declined", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Check localized time in student's timezone
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("John", email.body)
        self.assertIn("Mary Smith", email.body)
        self.assertIn("unavailable", email.body.lower())
        self.assertIn("alternative", email.body.lower())

        # Check multipart HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("America/New_York", html_content)
        self.assertIn("John", html_content)
        self.assertIn("Mary Smith", html_content)
        self.assertIn("unavailable", html_content.lower())

    def test_send_booking_declined_missing_student_email_skips(self):
        self.student_user.email = ""
        self.student_user.save()

        send_booking_declined_student_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_booking_declined_nonexistent_booking_skips(self):
        send_booking_declined_student_email_task(999999)
        self.assertEqual(len(mail.outbox), 0)

    def test_declined_task_retries_on_transient_error(self):
        with patch(
            "booking.emails.send_booking_declined_student_email",
            side_effect=smtplib.SMTPException("SMTP error"),
        ):
            with self.assertRaises(Exception):
                send_booking_declined_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    # --- Cancelled student notification task tests ---

    def test_send_booking_cancelled_student_email_success(self):
        self.booking.status = Booking.Status.CANCELLED
        self.booking.save()

        send_booking_cancelled_student_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Cancelled", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Check localized time in student's timezone
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("John", email.body)
        self.assertIn("Mary Smith", email.body)
        self.assertIn("cancelled", email.body.lower())

        # Check multipart HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("America/New_York", html_content)
        self.assertIn("John", html_content)
        self.assertIn("Mary Smith", html_content)
        self.assertIn("cancelled", html_content.lower())

    def test_send_booking_cancelled_missing_student_email_skips(self):
        self.student_user.email = ""
        self.student_user.save()

        send_booking_cancelled_student_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_booking_cancelled_nonexistent_booking_skips(self):
        send_booking_cancelled_student_email_task(999999)
        self.assertEqual(len(mail.outbox), 0)

    def test_cancelled_task_retries_on_transient_error(self):
        with patch(
            "booking.emails.send_booking_cancelled_student_email",
            side_effect=smtplib.SMTPException("SMTP error"),
        ):
            with self.assertRaises(Exception):
                send_booking_cancelled_student_email_task.apply(
                    args=[self.booking.id], throw=True
                )

    # --- Cancellation requested teacher alert task tests ---

    def test_send_cancellation_requested_teacher_email_success(self):
        self.booking.cancellation_requested = True
        self.booking.save()

        send_cancellation_requested_teacher_email_task(self.booking.id)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["teacher@englishwithmary.ir"])
        self.assertIn("Cancellation Request from John Doe", email.subject)

        # Check localized time in teacher's timezone (Asia/Tehran)
        local_start = timezone.localtime(self.start_at, self.teacher_tz)
        local_end = timezone.localtime(self.end_at, self.teacher_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")

        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("Asia/Tehran", email.body)
        self.assertIn("Mary", email.body)
        self.assertIn("John Doe", email.body)
        self.assertIn("student@example.com", email.body)
        self.assertIn(reverse("booking:teacher_dashboard"), email.body)

        # Check multipart HTML alternative
        self.assertEqual(len(email.alternatives), 1)
        html_content, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn(expected_date_str, html_content)
        self.assertIn(expected_time_str, html_content)
        self.assertIn("Asia/Tehran", html_content)
        self.assertIn("John Doe", html_content)
        self.assertIn(reverse("booking:teacher_dashboard"), html_content)

    def test_send_cancellation_requested_missing_teacher_email_skips(self):
        self.teacher_user.email = ""
        self.teacher_user.save()
        self.teacher.contact_email = ""
        self.teacher.save()

        send_cancellation_requested_teacher_email_task(self.booking.id)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_cancellation_requested_nonexistent_booking_skips(self):
        send_cancellation_requested_teacher_email_task(999999)
        self.assertEqual(len(mail.outbox), 0)

    def test_cancellation_requested_task_retries_on_transient_error(self):
        with patch(
            "booking.emails.send_cancellation_requested_teacher_email",
            side_effect=smtplib.SMTPException("SMTP error"),
        ):
            with self.assertRaises(Exception):
                send_cancellation_requested_teacher_email_task.apply(
                    args=[self.booking.id], throw=True
                )


class RespondToBookingNotificationTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 25
        cls.teacher.lesson_duration_minutes = 60
        cls.teacher.meeting_link = "https://meet.google.com/test-room"
        cls.teacher.save()

        cls.teacher_user.email = "teacher@englishwithmary.ir"
        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.email = "student@example.com"
        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        self.student_tz = ZoneInfo(self.student_user.timezone)
        future_date = timezone.localdate() + timedelta(days=3)
        self.start_at = timezone.datetime.combine(
            future_date, time(15, 0), tzinfo=ZoneInfo("UTC")
        )
        self.end_at = self.start_at + timedelta(minutes=60)

        self.booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.start_at,
            end_at=self.end_at,
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.PENDING,
        )

    def test_respond_to_booking_accept_dispatches_confirmation_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
                ),
                {"action": "accept"},
            )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertIn("unread_notifications_count", data)
        self.assertIn("marked_notification_ids", data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Confirmed", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Localized time check
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")
        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("https://meet.google.com/test-room", email.body)

        # Attachment check
        self.assertEqual(len(email.attachments), 1)
        filename, ics_content, mime = email.attachments[0]
        self.assertTrue(filename.endswith(".ics"))
        self.assertEqual(mime, "text/calendar")
        self.assertIn("STATUS:CONFIRMED", ics_content)
        self.assertIn("LOCATION:https://meet.google.com/test-room", ics_content)

    def test_respond_to_booking_decline_dispatches_declined_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
                ),
                {"action": "decline"},
            )

        self.assertEqual(response.status_code, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Request Declined", email.subject)
        self.assertNotIn("Lesson Confirmed", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Localized time check in student's timezone
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")
        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("unavailable", email.body.lower())
        self.assertIn("alternative", email.body.lower())

    def test_respond_to_cancellation_accept_dispatches_cancelled_email(self):
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.cancellation_requested = True
        self.booking.save()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
                ),
                {"action": "accept"},
            )

        self.assertEqual(response.status_code, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)
        self.assertFalse(self.booking.cancellation_requested)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Cancelled", email.subject)
        self.assertNotIn("Lesson Confirmed", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Localized time check in student's timezone
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")
        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("cancelled", email.body.lower())

    def test_respond_to_cancellation_accept_auto_marks_reminders_read(self):
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.cancellation_requested = True
        self.booking.save()

        notif_24h = notify_lesson_reminder_24h_student(self.booking)
        notif_1h = notify_lesson_reminder_1h_teacher(self.booking)
        self.assertFalse(notif_24h.is_read)
        self.assertFalse(notif_1h.is_read)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
                ),
                {"action": "accept"},
            )

        self.assertEqual(response.status_code, 200)
        notif_24h.refresh_from_db()
        notif_1h.refresh_from_db()
        self.assertTrue(notif_24h.is_read)
        self.assertTrue(notif_1h.is_read)

    def test_respond_to_cancellation_decline_does_not_dispatch_email(self):
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.cancellation_requested = True
        self.booking.save()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
                ),
                {"action": "decline"},
            )

        self.assertEqual(response.status_code, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)
        self.assertFalse(self.booking.cancellation_requested)
        self.assertEqual(len(mail.outbox), 0)

    def test_respond_to_booking_accept_marks_request_notification_as_read(self):
        notif = notify_booking_requested(self.booking)
        self.assertFalse(notif.is_read)

        response = self.teacher_client.post(
            reverse(
                "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
            ),
            {"action": "accept"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertIn(notif.id, data["marked_notification_ids"])
        self.assertEqual(data["unread_notifications_count"], 0)

        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
        self.assertIsNotNone(notif.read_at)

    def test_respond_to_booking_decline_marks_request_notification_as_read(self):
        notif = notify_booking_requested(self.booking)
        self.assertFalse(notif.is_read)

        response = self.teacher_client.post(
            reverse(
                "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
            ),
            {"action": "decline"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertIn(notif.id, data["marked_notification_ids"])
        self.assertEqual(data["unread_notifications_count"], 0)

        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
        self.assertIsNotNone(notif.read_at)

    def test_respond_to_cancellation_marks_cancellation_notification_as_read(self):
        self.booking.status = Booking.Status.CONFIRMED
        self.booking.cancellation_requested = True
        self.booking.save()

        notif = notify_cancellation_requested(self.booking)
        self.assertFalse(notif.is_read)

        response = self.teacher_client.post(
            reverse(
                "booking:respond_to_booking", kwargs={"booking_id": self.booking.id}
            ),
            {"action": "accept"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertIn(notif.id, data["marked_notification_ids"])

        notif.refresh_from_db()
        self.assertTrue(notif.is_read)

    def test_respond_to_expired_booking_does_not_dispatch_confirmation_email(self):
        # Create a stale booking in the past
        past_date = timezone.localdate() - timedelta(days=1)
        stale_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=timezone.datetime.combine(
                past_date, time(10, 0), tzinfo=ZoneInfo("UTC")
            ),
            end_at=timezone.datetime.combine(
                past_date, time(11, 0), tzinfo=ZoneInfo("UTC")
            ),
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.PENDING,
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking",
                    kwargs={"booking_id": stale_booking.id},
                ),
                {"action": "accept"},
            )

        self.assertEqual(response.status_code, 400)
        stale_booking.refresh_from_db()
        self.assertEqual(stale_booking.status, Booking.Status.EXPIRED)
        self.assertEqual(len(mail.outbox), 0)


class BookSlotViewNotificationTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 20
        cls.teacher.lesson_duration_minutes = 60
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = 5
        cls.teacher.trial_duration_minutes = 30
        cls.teacher.save()

        cls.teacher_user.email = "teacher@englishwithmary.ir"
        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.email = "student@example.com"
        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        self.teacher_tz = ZoneInfo(self.teacher_user.timezone)
        self.future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=self.future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        self.valid_start = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.teacher_tz
        )

    def test_book_slot_dispatches_notifications_on_commit(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.student_client.post(
                reverse("booking:book_slot"),
                {"start_at": self.valid_start.isoformat(), "lesson_option": "trial"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Booking.objects.count(), 1)
        booking = Booking.objects.first()
        self.assertEqual(len(mail.outbox), 2)

        recipients = {email.to[0] for email in mail.outbox}
        self.assertEqual(
            recipients, {"student@example.com", "teacher@englishwithmary.ir"}
        )

        student_local_start = booking.student_local_start
        student_local_end = booking.student_local_end
        student_date_str = student_local_start.strftime("%A, %B %d, %Y")
        student_time_str = f"{student_local_start.strftime('%H:%M')} – {student_local_end.strftime('%H:%M')}"

        student_email = next(e for e in mail.outbox if e.to == ["student@example.com"])
        self.assertIn("Lesson Request Received", student_email.subject)
        self.assertIn(student_date_str, student_email.body)
        self.assertIn(student_time_str, student_email.body)
        self.assertIn("America/New_York", student_email.body)
        self.assertEqual(len(student_email.alternatives), 1)
        self.assertIn(student_date_str, student_email.alternatives[0][0])
        self.assertIn(student_time_str, student_email.alternatives[0][0])

        teacher_local_start = booking.teacher_local_start
        teacher_local_end = booking.teacher_local_end
        teacher_date_str = teacher_local_start.strftime("%A, %B %d, %Y")
        teacher_time_str = f"{teacher_local_start.strftime('%H:%M')} – {teacher_local_end.strftime('%H:%M')}"

        teacher_email = next(
            e for e in mail.outbox if e.to == ["teacher@englishwithmary.ir"]
        )
        self.assertIn("New Lesson Request", teacher_email.subject)
        self.assertIn(teacher_date_str, teacher_email.body)
        self.assertIn(teacher_time_str, teacher_email.body)
        self.assertIn("Asia/Tehran", teacher_email.body)
        self.assertIn(reverse("booking:teacher_dashboard"), teacher_email.body)
        self.assertEqual(len(teacher_email.alternatives), 1)
        self.assertIn(teacher_date_str, teacher_email.alternatives[0][0])
        self.assertIn(teacher_time_str, teacher_email.alternatives[0][0])

    def test_failed_booking_does_not_send_notifications(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.student_client.post(
                reverse("booking:book_slot"),
                {"start_at": "invalid-date"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)


class CancelLessonNotificationTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 25
        cls.teacher.lesson_duration_minutes = 60
        cls.teacher.save()

        cls.teacher_user.email = "teacher@englishwithmary.ir"
        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.email = "student@example.com"
        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        self.student_tz = ZoneInfo(self.student_user.timezone)
        future_date = timezone.localdate() + timedelta(days=3)
        self.start_at = timezone.datetime.combine(
            future_date, time(16, 0), tzinfo=ZoneInfo("UTC")
        )
        self.end_at = self.start_at + timedelta(minutes=60)

        self.booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.start_at,
            end_at=self.end_at,
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.CONFIRMED,
        )

    def test_cancel_confirmed_lesson_dispatches_cancelled_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:cancel_lesson", kwargs={"booking_id": self.booking.id}
                ),
            )

        self.assertEqual(response.status_code, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["student@example.com"])
        self.assertIn("Lesson Cancelled", email.subject)
        self.assertIn("Mary Smith", email.subject)

        # Localized time check
        local_start = timezone.localtime(self.start_at, self.student_tz)
        local_end = timezone.localtime(self.end_at, self.student_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")
        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("America/New_York", email.body)
        self.assertIn("cancelled", email.body.lower())

    def test_cancel_confirmed_lesson_auto_marks_reminders_read(self):
        notif_24h = notify_lesson_reminder_24h_student(self.booking)
        notif_1h = notify_lesson_reminder_1h_teacher(self.booking)
        self.assertFalse(notif_24h.is_read)
        self.assertFalse(notif_1h.is_read)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:cancel_lesson", kwargs={"booking_id": self.booking.id}
                ),
            )

        self.assertEqual(response.status_code, 200)
        notif_24h.refresh_from_db()
        notif_1h.refresh_from_db()
        self.assertTrue(notif_24h.is_read)
        self.assertTrue(notif_1h.is_read)

    def test_cancel_awaiting_resolution_lesson_does_not_dispatch_email(self):
        past_date = timezone.localdate() - timedelta(days=1)
        past_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=timezone.datetime.combine(
                past_date, time(10, 0), tzinfo=ZoneInfo("UTC")
            ),
            end_at=timezone.datetime.combine(
                past_date, time(11, 0), tzinfo=ZoneInfo("UTC")
            ),
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.CONFIRMED,
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.teacher_client.post(
                reverse(
                    "booking:cancel_lesson", kwargs={"booking_id": past_booking.id}
                ),
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)


class RequestCancellationNotificationTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 25
        cls.teacher.lesson_duration_minutes = 60
        cls.teacher.save()

        cls.teacher_user.email = "teacher@englishwithmary.ir"
        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.email = "student@example.com"
        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        self.teacher_tz = ZoneInfo(self.teacher_user.timezone)
        self.start_at = (timezone.now() + timedelta(hours=12)).replace(
            minute=0, second=0, microsecond=0
        )
        self.end_at = self.start_at + timedelta(minutes=60)

        self.booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=self.start_at,
            end_at=self.end_at,
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.CONFIRMED,
        )

    def test_request_cancellation_dispatches_alert_to_teacher(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.student_client.post(
                reverse(
                    "booking:request_cancellation",
                    kwargs={"booking_id": self.booking.id},
                ),
            )

        self.assertEqual(response.status_code, 200)
        self.booking.refresh_from_db()
        self.assertTrue(self.booking.cancellation_requested)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["teacher@englishwithmary.ir"])
        self.assertIn("Cancellation Request from John Doe", email.subject)

        # Localized time check in teacher's timezone
        local_start = timezone.localtime(self.start_at, self.teacher_tz)
        local_end = timezone.localtime(self.end_at, self.teacher_tz)
        expected_time_str = (
            f"{local_start.strftime('%H:%M')} – {local_end.strftime('%H:%M')}"
        )
        expected_date_str = local_start.strftime("%A, %B %d, %Y")
        self.assertIn(expected_date_str, email.body)
        self.assertIn(expected_time_str, email.body)
        self.assertIn("Asia/Tehran", email.body)
        self.assertIn("John Doe", email.body)
        self.assertIn("student@example.com", email.body)
        self.assertIn(reverse("booking:teacher_dashboard"), email.body)

    def test_duplicate_request_cancellation_does_not_dispatch_email(self):
        self.booking.cancellation_requested = True
        self.booking.save()

        with self.captureOnCommitCallbacks(execute=True):
            response = self.student_client.post(
                reverse(
                    "booking:request_cancellation",
                    kwargs={"booking_id": self.booking.id},
                ),
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(len(mail.outbox), 0)


class BookingInPlatformNotificationCopyTests(RoleTestCase):
    """
    Unit tests asserting exact copy formatting and metadata for in-platform notifications
    across all booking lifecycle events (requested, confirmed, declined, cancellation requested,
    cancelled, expired) for both Trial and Regular lesson types.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = 25
        cls.teacher.lesson_duration_minutes = 50
        cls.teacher.offers_trial = True
        cls.teacher.trial_price = 10
        cls.teacher.trial_duration_minutes = 25
        cls.teacher.save()

        cls.teacher_user.first_name = "Mary"
        cls.teacher_user.last_name = "Smith"
        cls.teacher_user.timezone = "Asia/Tehran"
        cls.teacher_user.save()

        cls.student_user.first_name = "John"
        cls.student_user.last_name = "Doe"
        cls.student_user.timezone = "America/New_York"
        cls.student_user.save()

    def setUp(self):
        super().setUp()
        future_date = timezone.localdate() + timedelta(days=2)
        start_at = timezone.datetime.combine(
            future_date, time(10, 0), tzinfo=dt_timezone.utc
        )

        self.trial_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=25),
            duration_minutes=25,
            lesson_type=Booking.LessonType.TRIAL,
            price=self.teacher.trial_price,
            status=Booking.Status.PENDING,
        )

        future_date_2 = timezone.localdate() + timedelta(days=3)
        start_at_2 = timezone.datetime.combine(
            future_date_2, time(14, 0), tzinfo=dt_timezone.utc
        )
        self.regular_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=start_at_2,
            end_at=start_at_2 + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.PENDING,
        )

    def _expected_when(self, booking, recipient):
        local_dt = timezone.localtime(booking.start_at, ZoneInfo(recipient.timezone))
        hour_12 = local_dt.strftime("%I").lstrip("0") or "12"
        return (
            f"{local_dt.strftime('%a, %b')} {local_dt.day} at "
            f"{hour_12}:{local_dt.strftime('%M')} {local_dt.strftime('%p')}"
        )

    def test_notify_booking_requested_trial_copy(self):
        notif = notify_booking_requested(self.trial_booking)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.recipient, self.teacher_user)
        self.assertEqual(notif.actor, self.student_user)
        self.assertEqual(notif.event_type, Notification.EventType.BOOKING_REQUESTED)
        self.assertEqual(notif.title, "New Lesson Request")
        expected_when = self._expected_when(self.trial_booking, self.teacher_user)
        self.assertEqual(
            notif.message,
            f"John Doe requested a 25-minute Trial Lesson for {expected_when}.",
        )
        self.assertEqual(notif.metadata["lesson_type"], "trial")
        self.assertEqual(notif.metadata["lesson_duration"], 25)

    def test_notify_booking_requested_regular_copy(self):
        notif = notify_booking_requested(self.regular_booking)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.recipient, self.teacher_user)
        self.assertEqual(notif.actor, self.student_user)
        self.assertEqual(notif.event_type, Notification.EventType.BOOKING_REQUESTED)
        self.assertEqual(notif.title, "New Lesson Request")
        expected_when = self._expected_when(self.regular_booking, self.teacher_user)
        self.assertEqual(
            notif.message,
            f"John Doe requested a 50-minute Regular Lesson for {expected_when}.",
        )
        self.assertEqual(notif.metadata["lesson_type"], "regular")
        self.assertEqual(notif.metadata["lesson_duration"], 50)

    def test_notify_booking_confirmed_trial_and_regular_copy(self):
        trial_notif = notify_booking_confirmed(self.trial_booking)
        self.assertIsNotNone(trial_notif)
        self.assertEqual(trial_notif.recipient, self.student_user)
        self.assertEqual(trial_notif.actor, self.teacher_user)
        self.assertEqual(trial_notif.title, "Lesson Confirmed")
        trial_when = self._expected_when(self.trial_booking, self.student_user)
        self.assertEqual(
            trial_notif.message,
            f"Your Trial Lesson with Mary Smith on {trial_when} has been confirmed.",
        )
        self.assertEqual(trial_notif.metadata["lesson_type"], "trial")

        regular_notif = notify_booking_confirmed(self.regular_booking)
        self.assertIsNotNone(regular_notif)
        self.assertEqual(regular_notif.recipient, self.student_user)
        self.assertEqual(regular_notif.actor, self.teacher_user)
        self.assertEqual(regular_notif.title, "Lesson Confirmed")
        regular_when = self._expected_when(self.regular_booking, self.student_user)
        self.assertEqual(
            regular_notif.message,
            f"Your Regular Lesson with Mary Smith on {regular_when} has been confirmed.",
        )
        self.assertEqual(regular_notif.metadata["lesson_type"], "regular")

    def test_notify_booking_declined_trial_and_regular_copy(self):
        trial_notif = notify_booking_declined(self.trial_booking)
        self.assertIsNotNone(trial_notif)
        self.assertEqual(trial_notif.recipient, self.student_user)
        self.assertEqual(trial_notif.actor, self.teacher_user)
        self.assertEqual(trial_notif.title, "Lesson Request Declined")
        trial_when = self._expected_when(self.trial_booking, self.student_user)
        self.assertEqual(
            trial_notif.message,
            f"Mary Smith was unable to accept your Trial Lesson request for {trial_when}.",
        )
        self.assertEqual(trial_notif.metadata["lesson_type"], "trial")

        regular_notif = notify_booking_declined(self.regular_booking)
        self.assertIsNotNone(regular_notif)
        self.assertEqual(regular_notif.recipient, self.student_user)
        self.assertEqual(regular_notif.actor, self.teacher_user)
        self.assertEqual(regular_notif.title, "Lesson Request Declined")
        regular_when = self._expected_when(self.regular_booking, self.student_user)
        self.assertEqual(
            regular_notif.message,
            f"Mary Smith was unable to accept your Regular Lesson request for {regular_when}.",
        )
        self.assertEqual(regular_notif.metadata["lesson_type"], "regular")

    def test_notify_cancellation_requested_trial_and_regular_copy(self):
        trial_notif = notify_cancellation_requested(self.trial_booking)
        self.assertIsNotNone(trial_notif)
        self.assertEqual(trial_notif.recipient, self.teacher_user)
        self.assertEqual(trial_notif.actor, self.student_user)
        self.assertEqual(trial_notif.title, "Cancellation Requested")
        trial_when = self._expected_when(self.trial_booking, self.teacher_user)
        self.assertEqual(
            trial_notif.message,
            f"John Doe requested to cancel their Trial Lesson on {trial_when}.",
        )
        self.assertEqual(trial_notif.metadata["lesson_type"], "trial")

        regular_notif = notify_cancellation_requested(self.regular_booking)
        self.assertIsNotNone(regular_notif)
        self.assertEqual(regular_notif.recipient, self.teacher_user)
        self.assertEqual(regular_notif.actor, self.student_user)
        self.assertEqual(regular_notif.title, "Cancellation Requested")
        regular_when = self._expected_when(self.regular_booking, self.teacher_user)
        self.assertEqual(
            regular_notif.message,
            f"John Doe requested to cancel their Regular Lesson on {regular_when}.",
        )
        self.assertEqual(regular_notif.metadata["lesson_type"], "regular")

    def test_notify_booking_cancelled_trial_and_regular_copy(self):
        trial_notif = notify_booking_cancelled(self.trial_booking)
        self.assertIsNotNone(trial_notif)
        self.assertEqual(trial_notif.recipient, self.student_user)
        self.assertEqual(trial_notif.actor, self.teacher_user)
        self.assertEqual(trial_notif.title, "Lesson Cancelled")
        trial_when = self._expected_when(self.trial_booking, self.student_user)
        self.assertEqual(
            trial_notif.message,
            f"Your Trial Lesson with Mary Smith on {trial_when} has been cancelled.",
        )
        self.assertEqual(trial_notif.metadata["lesson_type"], "trial")

        regular_notif = notify_booking_cancelled(self.regular_booking)
        self.assertIsNotNone(regular_notif)
        self.assertEqual(regular_notif.recipient, self.student_user)
        self.assertEqual(regular_notif.actor, self.teacher_user)
        self.assertEqual(regular_notif.title, "Lesson Cancelled")
        regular_when = self._expected_when(self.regular_booking, self.student_user)
        self.assertEqual(
            regular_notif.message,
            f"Your Regular Lesson with Mary Smith on {regular_when} has been cancelled.",
        )
        self.assertEqual(regular_notif.metadata["lesson_type"], "regular")

    def test_notify_booking_expired_trial_and_regular_copy(self):
        trial_notifs = notify_booking_expired(self.trial_booking)
        self.assertEqual(len(trial_notifs), 2)
        trial_student_notif, trial_teacher_notif = trial_notifs
        self.assertEqual(trial_student_notif.title, "Lesson Request Expired")
        trial_student_when = self._expected_when(self.trial_booking, self.student_user)
        trial_teacher_when = self._expected_when(self.trial_booking, self.teacher_user)
        self.assertEqual(
            trial_student_notif.message,
            f"Your Trial Lesson request with Mary Smith for {trial_student_when} has expired.",
        )
        self.assertEqual(trial_student_notif.metadata["lesson_type"], "trial")
        self.assertEqual(trial_teacher_notif.title, "Lesson Request Expired")
        self.assertEqual(
            trial_teacher_notif.message,
            f"The Trial Lesson request from John Doe for {trial_teacher_when} has expired.",
        )
        self.assertEqual(trial_teacher_notif.metadata["lesson_type"], "trial")

        regular_notifs = notify_booking_expired(self.regular_booking)
        self.assertEqual(len(regular_notifs), 2)
        regular_student_notif, regular_teacher_notif = regular_notifs
        self.assertEqual(regular_student_notif.title, "Lesson Request Expired")
        regular_student_when = self._expected_when(
            self.regular_booking, self.student_user
        )
        regular_teacher_when = self._expected_when(
            self.regular_booking, self.teacher_user
        )
        self.assertEqual(
            regular_student_notif.message,
            f"Your Regular Lesson request with Mary Smith for {regular_student_when} has expired.",
        )
        self.assertEqual(regular_student_notif.metadata["lesson_type"], "regular")
        self.assertEqual(regular_teacher_notif.title, "Lesson Request Expired")
        self.assertEqual(
            regular_teacher_notif.message,
            f"The Regular Lesson request from John Doe for {regular_teacher_when} has expired.",
        )
        self.assertEqual(regular_teacher_notif.metadata["lesson_type"], "regular")

    def test_notify_booking_expired_marks_teacher_request_notification_as_read(self):
        # Create an unread booking_requested notification for the teacher
        notif_requested = notify_booking_requested(self.trial_booking)
        self.assertIsNotNone(notif_requested)
        self.assertFalse(notif_requested.is_read)

        notify_booking_expired(self.trial_booking)

        notif_requested.refresh_from_db()
        self.assertTrue(notif_requested.is_read)
        self.assertIsNotNone(notif_requested.read_at)

    def test_mark_booking_requests_read_marks_requested_and_cancellation_notifications(
        self,
    ):
        notif_requested = notify_booking_requested(self.regular_booking)
        notif_cancelled = notify_cancellation_requested(self.regular_booking)

        # Create another notification for a different booking
        notif_other = notify_booking_requested(self.trial_booking)

        self.assertFalse(notif_requested.is_read)
        self.assertFalse(notif_cancelled.is_read)
        self.assertFalse(notif_other.is_read)

        marked_ids, unread_count = mark_booking_requests_read(self.regular_booking)

        notif_requested.refresh_from_db()
        notif_cancelled.refresh_from_db()
        notif_other.refresh_from_db()

        self.assertTrue(notif_requested.is_read)
        self.assertTrue(notif_cancelled.is_read)
        self.assertFalse(notif_other.is_read)
        self.assertCountEqual(marked_ids, [notif_requested.id, notif_cancelled.id])
        self.assertEqual(unread_count, 1)

    def test_notify_lesson_reminder_24h_student_copy_and_attributes(self):
        notif = notify_lesson_reminder_24h_student(self.trial_booking)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.recipient, self.student_user)
        self.assertIsNone(notif.actor)
        self.assertEqual(notif.event_type, Notification.EventType.LESSON_REMINDER_24H)
        self.assertEqual(notif.level, Notification.Level.INFO)
        self.assertEqual(notif.title, "Upcoming Lesson Reminder")
        expected_when = self._expected_when(self.trial_booking, self.student_user)
        self.assertEqual(
            notif.message,
            f"Your 25-minute Trial Lesson with Mary Smith is scheduled for tomorrow ({expected_when}).",
        )
        expected_url = (
            f"{reverse('booking:student_dashboard')}#booking-{self.trial_booking.id}"
        )
        self.assertEqual(notif.action_url, expected_url)
        self.assertEqual(notif.metadata["booking_id"], self.trial_booking.id)
        self.assertEqual(notif.metadata["lesson_duration"], 25)
        self.assertEqual(notif.metadata["lesson_type"], "trial")
        self.assertEqual(notif.metadata["participant_name"], "Mary Smith")

    def test_notifications_format_start_at_in_exact_recipient_timezone_literals(self):
        """Fixed UTC instant renders in Asia/Tehran (+03:30) for teacher and America/New_York (-05:00) for student."""
        fixed_start = timezone.datetime(2026, 12, 10, 16, 0, tzinfo=dt_timezone.utc)
        fixed_booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=fixed_start,
            end_at=fixed_start + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            price=self.teacher.lesson_price,
            status=Booking.Status.PENDING,
        )

        # 16:00 UTC == 7:30 PM in Asia/Tehran (+03:30)
        teacher_req = notify_booking_requested(fixed_booking)
        self.assertEqual(
            teacher_req.message,
            "John Doe requested a 50-minute Regular Lesson for Thu, Dec 10 at 7:30 PM.",
        )

        # 16:00 UTC == 11:00 AM in America/New_York (EST, -05:00)
        student_conf = notify_booking_confirmed(fixed_booking)
        self.assertEqual(
            student_conf.message,
            "Your Regular Lesson with Mary Smith on Thu, Dec 10 at 11:00 AM has been confirmed.",
        )

    def test_notify_lesson_reminder_1h_student_copy_and_attributes(self):
        notif = notify_lesson_reminder_1h_student(self.regular_booking)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.recipient, self.student_user)
        self.assertIsNone(notif.actor)
        self.assertEqual(notif.event_type, Notification.EventType.LESSON_REMINDER_1H)
        self.assertEqual(notif.level, Notification.Level.WARNING)
        self.assertEqual(notif.title, "Lesson Starting Soon")
        self.assertEqual(
            notif.message,
            "Your 50-minute Regular Lesson with Mary Smith starts in 1 hour.",
        )
        expected_url = (
            f"{reverse('booking:student_dashboard')}#booking-{self.regular_booking.id}"
        )
        self.assertEqual(notif.action_url, expected_url)
        self.assertEqual(notif.metadata["booking_id"], self.regular_booking.id)
        self.assertEqual(notif.metadata["lesson_duration"], 50)
        self.assertEqual(notif.metadata["lesson_type"], "regular")
        self.assertEqual(notif.metadata["participant_name"], "Mary Smith")

    def test_notify_lesson_reminder_1h_teacher_copy_and_attributes(self):
        notif = notify_lesson_reminder_1h_teacher(self.regular_booking)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.recipient, self.teacher_user)
        self.assertIsNone(notif.actor)
        self.assertEqual(notif.event_type, Notification.EventType.LESSON_REMINDER_1H)
        self.assertEqual(notif.level, Notification.Level.WARNING)
        self.assertEqual(notif.title, "Lesson Starting Soon")
        self.assertEqual(
            notif.message,
            "Your 50-minute Regular Lesson with John Doe starts in 1 hour.",
        )
        expected_url = (
            f"{reverse('booking:teacher_dashboard')}#booking-{self.regular_booking.id}"
        )
        self.assertEqual(notif.action_url, expected_url)
        self.assertEqual(notif.metadata["booking_id"], self.regular_booking.id)
        self.assertEqual(notif.metadata["lesson_duration"], 50)
        self.assertEqual(notif.metadata["lesson_type"], "regular")
        self.assertEqual(notif.metadata["participant_name"], "John Doe")

    def test_mark_booking_reminders_read_marks_24h_and_1h_for_both_users(self):
        # Reminders for regular_booking
        notif_24h_student = notify_lesson_reminder_24h_student(self.regular_booking)
        notif_1h_student = notify_lesson_reminder_1h_student(self.regular_booking)
        notif_1h_teacher = notify_lesson_reminder_1h_teacher(self.regular_booking)

        # Reminder for trial_booking (different booking)
        notif_other_student = notify_lesson_reminder_24h_student(self.trial_booking)

        self.assertFalse(notif_24h_student.is_read)
        self.assertFalse(notif_1h_student.is_read)
        self.assertFalse(notif_1h_teacher.is_read)
        self.assertFalse(notif_other_student.is_read)

        mark_booking_reminders_read(self.regular_booking)

        notif_24h_student.refresh_from_db()
        notif_1h_student.refresh_from_db()
        notif_1h_teacher.refresh_from_db()
        notif_other_student.refresh_from_db()

        self.assertTrue(notif_24h_student.is_read)
        self.assertTrue(notif_1h_student.is_read)
        self.assertTrue(notif_1h_teacher.is_read)
        self.assertFalse(notif_other_student.is_read)

    def test_notify_booking_cancelled_automatically_marks_reminders_as_read(self):
        notif_24h_student = notify_lesson_reminder_24h_student(self.regular_booking)
        notif_1h_teacher = notify_lesson_reminder_1h_teacher(self.regular_booking)

        self.assertFalse(notif_24h_student.is_read)
        self.assertFalse(notif_1h_teacher.is_read)

        cancel_notif = notify_booking_cancelled(self.regular_booking)
        self.assertIsNotNone(cancel_notif)

        notif_24h_student.refresh_from_db()
        notif_1h_teacher.refresh_from_db()

        self.assertTrue(notif_24h_student.is_read)
        self.assertTrue(notif_1h_teacher.is_read)
