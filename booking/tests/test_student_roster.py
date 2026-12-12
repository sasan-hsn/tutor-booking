from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from accounts.avatar_utils import AVATAR_COLORS, get_avatar_color
from accounts.tests.base import RoleTestCase
from booking.models import Booking

User = get_user_model()


class TeacherStudentManagementRosterTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("20.00")
        cls.teacher.save()

    def test_student_roster_renders_icon_only_send_message_button_and_filters(self):
        """
        Each student row in teacher_student_management.html renders an icon-only
        Send message trigger with tooltip, plus live search and All/Active filters.
        """
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.CONFIRMED,
            price=Decimal("20.00"),
        )

        response = self.teacher_client.get(reverse("booking:student_management"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "booking/teacher_student_management.html")

        expected_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.student_user.username},
        )
        self.assertContains(response, expected_url)
        self.assertContains(response, 'title="Send message"')
        self.assertContains(response, 'aria-label="Send message"')
        self.assertContains(response, "bi-chat-dots")
        self.assertNotContains(response, "<span>Message Student</span>")
        self.assertContains(response, 'placeholder="Search by name or email..."')
        self.assertContains(response, 'data-roster-filter="all"')
        self.assertContains(response, 'data-roster-filter="active"')

    def test_student_roster_sorts_by_previous_lesson_desc_with_deterministic_ties(self):
        now = timezone.now()
        s_recent = self.student_user
        s_recent.first_name = "Zoe"
        s_recent.save(update_fields=["first_name"])

        s_tie_a = User.objects.create_user(
            username="tie_a",
            email="tie_a@example.com",
            password="password123",
            first_name="Aaron",
            role=User.Role.STUDENT,
        )
        s_tie_b = User.objects.create_user(
            username="tie_b",
            email="tie_b@example.com",
            password="password123",
            first_name="Bella",
            role=User.Role.STUDENT,
        )
        s_none_a = User.objects.create_user(
            username="none_a",
            email="none_a@example.com",
            password="password123",
            first_name="Adam",
            role=User.Role.STUDENT,
        )
        s_none_b = User.objects.create_user(
            username="none_b",
            email="none_b@example.com",
            password="password123",
            first_name="Clara",
            role=User.Role.STUDENT,
        )

        # s_recent: previous lesson 1 day ago
        Booking.objects.create(
            student=s_recent,
            teacher=self.teacher,
            start_at=now - timedelta(days=1),
            end_at=now - timedelta(days=1) + timedelta(minutes=50),
            lesson_type=Booking.LessonType.REGULAR,
            duration_minutes=50,
            status=Booking.Status.COMPLETED,
            price=Decimal("20.00"),
        )
        # s_tie_a and s_tie_b: identical previous lesson timestamp 3 days ago
        same_past_start = now - timedelta(days=3)
        for st in (s_tie_b, s_tie_a):
            Booking.objects.create(
                student=st,
                teacher=self.teacher,
                start_at=same_past_start,
                end_at=same_past_start + timedelta(minutes=50),
                lesson_type=Booking.LessonType.REGULAR,
                duration_minutes=50,
                status=Booking.Status.COMPLETED,
                price=Decimal("20.00"),
            )
        # s_none_a and s_none_b: only upcoming lessons (no previous lesson)
        for idx, st in enumerate((s_none_b, s_none_a), start=1):
            Booking.objects.create(
                student=st,
                teacher=self.teacher,
                start_at=now + timedelta(days=idx),
                end_at=now + timedelta(days=idx, minutes=50),
                lesson_type=Booking.LessonType.REGULAR,
                duration_minutes=50,
                status=Booking.Status.CONFIRMED,
                price=Decimal("20.00"),
            )

        response = self.teacher_client.get(reverse("booking:student_management"))
        self.assertEqual(response.status_code, 200)
        ordered_ids = [s.id for s in response.context["students"]]
        self.assertEqual(
            ordered_ids,
            [s_recent.id, s_tie_a.id, s_tie_b.id, s_none_a.id, s_none_b.id],
        )

    def test_avatar_colors_are_cohesive_hex_strings(self):
        self.assertGreaterEqual(len(AVATAR_COLORS), 6)
        for idx in range(len(AVATAR_COLORS)):
            color = get_avatar_color(idx)
            self.assertRegex(color, r"^#[0-9A-Fa-f]{6}$")

    def test_student_roster_empty_state_has_no_message_button(self):
        """When teacher has no enrolled students, empty state is shown without action button."""
        response = self.teacher_client.get(reverse("booking:student_management"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You don't have any students yet.")
        self.assertNotContains(response, "Send message")
