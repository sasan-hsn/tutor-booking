import json
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from booking.models import Booking
from chat.models import Conversation
from chat.services import record_booking_event, send_message
from chat.utils import CHAT_RATE_LIMIT, record_chat_message
from portfolio.models import TeacherProfile

User = get_user_model()


class ChatViewsIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.student = User.objects.create_user(
            username="student_user",
            email="student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.teacher = User.objects.create_user(
            username="teacher_user",
            email="teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.unverified_student = User.objects.create_user(
            username="unverified_student",
            email="unverified@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        self.other_teacher = User.objects.create_user(
            username="other_teacher",
            email="other_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_student = User.objects.create_user(
            username="other_student",
            email="other_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

        self.client = Client()

    def tearDown(self):
        cache.clear()

    # --- Test /messages/with/<username>/ ---

    def test_start_conversation_redirects_unauthenticated(self):
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_start_conversation_student_to_teacher_creates_and_redirects(self):
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        expected_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        self.assertRedirects(response, expected_url)

    def test_start_conversation_preserves_encoded_draft_and_prefills_composer(self):
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        draft_text = "Hi Mary, I'd like to coordinate another payment method."
        response = self.client.get(url, {"draft": draft_text})
        self.assertEqual(response.status_code, 302)

        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        expected_base = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        parsed = urlparse(response.url)
        self.assertEqual(parsed.path, expected_base)
        self.assertEqual(parse_qs(parsed.query).get("draft"), [draft_text])

        detail_res = self.client.get(response.url)
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(
            detail_res,
            "Hi Mary, I&#x27;d like to coordinate another payment method.",
        )

    def test_start_conversation_ignores_blank_draft_query_param(self):
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        response = self.client.get(url, {"draft": "   "})
        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        expected_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        self.assertRedirects(response, expected_url)

    def test_conversation_detail_html_escapes_malicious_draft_text(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        self.client.force_login(self.student)
        response = self.client.get(url, {"draft": "<script>alert(1)</script>Hello"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;Hello", html)

    def test_start_conversation_teacher_to_student_creates_and_redirects(self):
        self.client.force_login(self.teacher)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.student.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        expected_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        self.assertRedirects(response, expected_url)

    def test_start_conversation_bidirectional_idempotency(self):
        # 1. Student initiates conversation with Teacher
        self.client.force_login(self.student)
        student_init_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        resp_student = self.client.get(student_init_url)
        self.assertEqual(resp_student.status_code, 302)
        conv_student = Conversation.objects.get(
            student=self.student, teacher=self.teacher
        )
        expected_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv_student.id}
        )
        self.assertRedirects(resp_student, expected_url)

        # 2. Teacher initiates conversation with that same Student
        self.client.force_login(self.teacher)
        teacher_init_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.student.username},
        )
        resp_teacher = self.client.get(teacher_init_url)
        self.assertEqual(resp_teacher.status_code, 302)
        self.assertRedirects(resp_teacher, expected_url)

        # Verify exact same conversation and no duplicate created
        self.assertEqual(
            Conversation.objects.filter(
                student=self.student, teacher=self.teacher
            ).count(),
            1,
        )
        self.assertEqual(Conversation.objects.count(), 1)

    def test_start_conversation_blocked_for_unverified_student(self):
        self.client.force_login(self.unverified_student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Please verify your email", status_code=403)

    def test_start_conversation_unverified_student_targeting_non_teacher_forbidden(
        self,
    ):
        """Role check takes precedence over email verification check for non-teachers."""
        self.client.force_login(self.unverified_student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.other_student.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "Please verify your email", status_code=403)

    def test_start_conversation_unverified_target_teacher_forbidden(self):
        unverified_teacher = User.objects.create_user(
            username="unverified_teacher",
            email="unverified_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=False,
        )
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": unverified_teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_start_conversation_student_to_student_forbidden(self):
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.other_student.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_start_conversation_teacher_to_teacher_forbidden(self):
        self.client.force_login(self.teacher)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.other_teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_start_conversation_self_messaging_forbidden(self):
        # Student cannot message self
        self.client.force_login(self.student)
        student_self_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.student.username},
        )
        resp1 = self.client.get(student_self_url)
        self.assertEqual(resp1.status_code, 403)

        # Teacher cannot message self
        self.client.force_login(self.teacher)
        teacher_self_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher.username},
        )
        resp2 = self.client.get(teacher_self_url)
        self.assertEqual(resp2.status_code, 403)

    def test_start_conversation_nonexistent_user_returns_404(self):
        self.client.force_login(self.student)
        url_nonexistent = reverse(
            "chat:start_conversation",
            kwargs={"username": "nobody_exists"},
        )
        response = self.client.get(url_nonexistent)
        self.assertEqual(response.status_code, 404)

    def test_start_conversation_inactive_teacher_returns_404(self):
        inactive_teacher = User.objects.create_user(
            username="inactive_teacher",
            email="inactive_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
            is_active=False,
        )
        self.client.force_login(self.student)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": inactive_teacher.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_start_conversation_inactive_student_returns_404(self):
        inactive_student = User.objects.create_user(
            username="inactive_student",
            email="inactive_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
            is_active=False,
        )
        self.client.force_login(self.teacher)
        url = reverse(
            "chat:start_conversation",
            kwargs={"username": inactive_student.username},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    # --- Test /messages/<conversation_id>/ ---

    def test_conversation_detail_access_control(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})

        # Anonymous -> login redirect
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

        # Outsider user -> 404
        self.client.force_login(self.other_student)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

        # Authorized student -> 200
        self.client.force_login(self.student)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        # Authorized teacher -> 200
        self.client.force_login(self.teacher)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_conversation_detail_advances_watermark_for_viewer(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conversation=conv, sender=self.student, text="Hello!")
        msg2 = send_message(
            conversation=conv, sender=self.student, text="Are you available?"
        )

        self.client.force_login(self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        conv.refresh_from_db()
        self.assertEqual(conv.teacher_last_read_message_id, msg2.id)
        self.assertEqual(response.context["unread_chat_count"], 0)
        self.assertContains(response, 'id="inboxStudentSearch"')

    def test_conversation_detail_renders_autofocused_composer(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        self.client.force_login(self.student)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="chatInput"')
        self.assertContains(response, "autofocus")
        self.assertContains(response, "input.focus();")

    def test_conversation_detail_renders_linkified_text(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(
            conversation=conv,
            sender=self.student,
            text="Check our resource: https://example.com/grammar",
        )

        self.client.force_login(self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="https://example.com/grammar"')
        self.assertContains(response, 'target="_blank"')
        self.assertContains(response, 'rel="noopener noreferrer"')

    def test_conversation_detail_renders_read_receipts_and_typing_indicator(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        msg1 = send_message(conversation=conv, sender=self.student, text="Read message")
        send_message(conversation=conv, sender=self.student, text="Unread message")

        # Teacher has read msg1 but not msg2
        conv.teacher_last_read_message_id = msg1.id
        conv.save()

        # Student views conversation
        self.client.force_login(self.student)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counterpart_watermark"], msg1.id)
        self.assertContains(response, 'id="chatTypingIndicator"')
        self.assertContains(response, 'data-read="true"')
        self.assertContains(response, 'data-read="false"')
        self.assertFalse(response.context["has_more_history"])

    # --- Test /messages/<conversation_id>/send/ ---

    def test_send_message_unauthenticated(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(url, {"text": "Test"})
        self.assertEqual(response.status_code, 302)

    def test_send_message_unverified_student_blocked(self):
        conv = Conversation.objects.create(
            student=self.unverified_student, teacher=self.teacher
        )
        self.client.force_login(self.unverified_student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(url, {"text": "Test message"})
        self.assertEqual(response.status_code, 403)
        data = json.loads(response.content)
        self.assertEqual(data.get("error"), "email_unverified")

    def test_send_message_outsider_blocked(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.client.force_login(self.other_student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(url, {"text": "Intrusion"})
        self.assertEqual(response.status_code, 404)

    def test_send_message_empty_text_rejected(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.client.force_login(self.student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(url, {"text": "   "})
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertIn("error", data)

    def test_send_message_over_2000_chars_rejected(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.client.force_login(self.student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(url, {"text": "a" * 2001})
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertIn("error", data)

    def test_send_message_success_json_and_db_state(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.client.force_login(self.student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})
        response = self.client.post(
            url, {"text": "Hello teacher, look at https://example.com!"}
        )

        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data.get("success"))
        self.assertIn("message", data)
        msg_data = data["message"]
        self.assertEqual(msg_data["sender_id"], self.student.id)
        self.assertIn('href="https://example.com"', msg_data["rendered_text"])

        conv.refresh_from_db()
        self.assertEqual(conv.student_last_read_message_id, msg_data["id"])
        self.assertEqual(
            conv.last_message_snippet, "Hello teacher, look at https://example.com!"
        )

    def test_send_message_rate_limiting(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.client.force_login(self.student)
        url = reverse("chat:send_message", kwargs={"conversation_id": conv.id})

        # Pre-seed rate limit cache to CHAT_RATE_LIMIT
        for _ in range(CHAT_RATE_LIMIT):
            record_chat_message(user_id=self.student.id, ip="127.0.0.1")

        response = self.client.post(url, {"text": "Blocked by rate limit"})
        self.assertEqual(response.status_code, 429)
        data = json.loads(response.content)
        self.assertEqual(data.get("error"), "rate_limited")
        self.assertIn("retry_after", data)

    # --- Test /messages/ (Inbox) ---

    def test_inbox_redirects_unauthenticated(self):
        url = reverse("chat:inbox")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_inbox_lists_active_conversations_ordered_by_last_message_at_desc(self):
        # Teacher has conversations with two students
        conv1 = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conv1, sender=self.student, text="First conversation message")

        conv2 = Conversation.objects.create(
            student=self.other_student, teacher=self.teacher
        )
        send_message(
            conv2, sender=self.other_student, text="Second conversation message"
        )

        # Third conversation that is uninitiated
        third_student = User.objects.create_user(
            username="third_student",
            email="third_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        Conversation.objects.create(student=third_student, teacher=self.teacher)

        self.client.force_login(self.teacher)
        url = reverse("chat:inbox")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        conversations = response.context["conversations"]
        # conv2 should be first, then conv1. conv3 should be omitted.
        self.assertEqual(len(conversations), 2)
        self.assertEqual(conversations[0]["conversation"].id, conv2.id)
        self.assertEqual(conversations[1]["conversation"].id, conv1.id)

    def test_inbox_omits_uninitiated_conversations(self):
        # Conversation with no messages (last_message_at is None)
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        self.assertIsNone(conv.last_message_at)

        self.client.force_login(self.teacher)
        url = reverse("chat:inbox")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["conversations"]), 0)

    def test_inbox_displays_counterpart_info_and_unread_count(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        msg1 = send_message(conv, sender=self.student, text="Message 1 from student")
        send_message(conv, sender=self.student, text="Message 2 from student")

        # Teacher has not read any message
        self.client.force_login(self.teacher)
        url = reverse("chat:inbox")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        item = response.context["conversations"][0]
        self.assertEqual(item["counterpart"], self.student)
        self.assertEqual(item["unread_count"], 2)
        self.assertEqual(
            item["conversation"].last_message_snippet, "Message 2 from student"
        )
        self.assertContains(response, self.student.username)
        self.assertContains(response, "Message 2 from student")

        # Now teacher marks msg1 as read
        Conversation.objects.filter(id=conv.id).update(
            teacher_last_read_message_id=msg1.id
        )
        response = self.client.get(url)
        item = response.context["conversations"][0]
        self.assertEqual(item["unread_count"], 1)

    def test_inbox_accessible_by_teacher(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conv, sender=self.student, text="Hello teacher!")

        self.client.force_login(self.teacher)
        url = reverse("chat:inbox")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        item = response.context["conversations"][0]
        self.assertEqual(item["counterpart"], self.student)
        self.assertEqual(item["unread_count"], 1)

    # --- Test /messages/<conversation_id>/history/ ---

    def test_conversation_history_access_control(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conv, sender=self.student, text="Hello")
        url = reverse("chat:conversation_history", kwargs={"conversation_id": conv.id})

        # Anonymous -> 302
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)

        # Outsider user -> 404
        self.client.force_login(self.other_student)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

        # Non-GET -> 405
        self.client.force_login(self.student)
        post_response = self.client.post(url)
        self.assertEqual(post_response.status_code, 405)

    def test_conversation_history_reverse_pagination(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        messages = []
        for i in range(45):
            msg = send_message(conv, sender=self.student, text=f"Message {i + 1}")
            messages.append(msg)

        # Initial page view only loads the latest 30 messages (Message 16 to 45)
        self.client.force_login(self.student)
        detail_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        response = self.client.get(detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["messages"]), 30)
        self.assertTrue(response.context["has_more_history"])
        oldest_initial = response.context["messages"][0]
        self.assertEqual(oldest_initial.text, "Message 16")

        # Now paginate before oldest_initial.id
        history_url = reverse(
            "chat:conversation_history", kwargs={"conversation_id": conv.id}
        )
        history_response = self.client.get(f"{history_url}?before={oldest_initial.id}")
        self.assertEqual(history_response.status_code, 200)
        data = json.loads(history_response.content)

        # Should return 15 remaining messages (Message 1 to 15) in chronological order
        self.assertEqual(len(data["messages"]), 15)
        self.assertEqual(data["messages"][0]["text"], "Message 1")
        self.assertEqual(data["messages"][-1]["text"], "Message 15")
        self.assertFalse(data["has_more"])

    def test_conversation_history_multi_page_pagination(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        messages = []
        for i in range(70):
            msg = send_message(conv, sender=self.student, text=f"Message {i + 1}")
            messages.append(msg)

        self.client.force_login(self.student)
        history_url = reverse(
            "chat:conversation_history", kwargs={"conversation_id": conv.id}
        )

        # Request before msg 70 (latest)
        latest_id = messages[-1].id
        res1 = self.client.get(f"{history_url}?before={latest_id}")
        self.assertEqual(res1.status_code, 200)
        data1 = json.loads(res1.content)
        self.assertEqual(len(data1["messages"]), 30)
        self.assertTrue(data1["has_more"])
        # Should be messages 40 to 69 (30 messages)
        self.assertEqual(data1["messages"][-1]["id"], messages[-2].id)

        # Request before oldest of page 1
        oldest_id_p1 = data1["messages"][0]["id"]
        res2 = self.client.get(f"{history_url}?before={oldest_id_p1}")
        data2 = json.loads(res2.content)
        self.assertEqual(len(data2["messages"]), 30)
        self.assertTrue(data2["has_more"])

        # Request before oldest of page 2
        oldest_id_p2 = data2["messages"][0]["id"]
        res3 = self.client.get(f"{history_url}?before={oldest_id_p2}")
        data3 = json.loads(res3.content)
        self.assertEqual(len(data3["messages"]), 9)  # 70 - 1 - 30 - 30 = 9
        self.assertFalse(data3["has_more"])

    def test_conversation_history_invalid_before_parameter(self):
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conv, sender=self.student, text="Hello")

        self.client.force_login(self.student)
        history_url = reverse(
            "chat:conversation_history", kwargs={"conversation_id": conv.id}
        )

        # Non-integer before
        res = self.client.get(f"{history_url}?before=abc")
        self.assertEqual(res.status_code, 400)

        # Negative before
        res2 = self.client.get(f"{history_url}?before=-5")
        self.assertEqual(res2.status_code, 400)

    # --- Test Booking Context Drawer & System Event Cards ---

    def test_conversation_detail_displays_upcoming_booking_in_drawer(self):
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={
                "hourly_rate": Decimal("30.00"),
                "meeting_link": "https://meet.jit.si/lesson-123",
            },
        )
        now = timezone.now() + timedelta(days=1)
        booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=now,
            end_at=now + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.CONFIRMED,
            price=Decimal("30.00"),
        )
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)

        self.client.force_login(self.student)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["upcoming_booking"], booking)
        self.assertContains(response, "chat-lesson-drawer")
        self.assertContains(response, "Next Lesson:")
        self.assertContains(response, "Confirmed")
        self.assertContains(response, "50m Regular Lesson")

    def test_conversation_detail_renders_system_event_cards(self):
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        now = timezone.now() + timedelta(days=3)
        booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=now,
            end_at=now + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.PENDING,
            price=Decimal("30.00"),
        )
        record_booking_event(booking, "booking_requested")

        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)

        # 1. Student view: purely informational divider, waiting for confirmation, NO action button
        self.client.force_login(self.student)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "chat-system-divider")
        self.assertNotContains(response, "chat-system-event-pill")
        self.assertContains(response, "Lesson requested")
        self.assertContains(response, "Waiting for confirmation")
        self.assertNotContains(
            response, f'<a href="{reverse("booking:teacher_dashboard")}"'
        )

        # 2. Teacher view: actionable notice with Review Request button
        self.client.force_login(self.teacher)
        response_teacher = self.client.get(url)
        self.assertEqual(response_teacher.status_code, 200)
        self.assertContains(response_teacher, "chat-system-divider")
        self.assertNotContains(response_teacher, "chat-system-event-pill")
        self.assertContains(response_teacher, "Lesson request from")
        self.assertContains(
            response_teacher, f'<a href="{reverse("booking:teacher_dashboard")}"'
        )
        self.assertContains(response_teacher, "Review Request")

        # 3. Once booking is confirmed (resolved), stale "Review Request" link is suppressed
        booking.status = Booking.Status.CONFIRMED
        booking.save(update_fields=["status"])
        response_resolved = self.client.get(url)
        self.assertEqual(response_resolved.status_code, 200)
        timeline_html = response_resolved.content.decode("utf-8").split(
            '<div class="chat-input-area">'
        )[0]
        self.assertNotIn("Review Request", timeline_html)
        self.assertNotIn("divider-action-link", timeline_html)

    def test_conversation_detail_suppresses_review_link_on_past_pending_and_resolved_cancellation(
        self,
    ):
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        past_start = timezone.now() - timedelta(hours=3)
        past_booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=past_start,
            end_at=past_start + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.PENDING,
            price=Decimal("30.00"),
        )
        record_booking_event(past_booking, "booking_requested")

        future_start = timezone.now() + timedelta(days=2)
        cancelled_booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=future_start,
            end_at=future_start + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.CANCELLED,
            cancellation_requested=False,
            price=Decimal("30.00"),
        )
        record_booking_event(cancelled_booking, "cancellation_requested")

        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        self.client.force_login(self.teacher)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        timeline_html = response.content.decode("utf-8").split(
            '<div class="chat-input-area">'
        )[0]
        self.assertNotIn("Review Request", timeline_html)
        self.assertNotIn("divider-action-link", timeline_html)

    def test_chat_full_viewport_framing_landmarks_title_and_counterpart_avatar(self):
        self.teacher.first_name = "Mary"
        self.teacher.last_name = "Smith"
        self.teacher.save()
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        teacher_profile.profile_picture = "profile_pictures/mary_avatar.jpg"
        teacher_profile.save()

        student_profile = self.student.student_profile
        student_profile.profile_picture = "profile_pictures/alice_avatar.jpg"
        student_profile.save()

        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        send_message(conv, sender=self.student, text="Hello teacher!")

        # Teacher inbox (/messages/)
        self.client.force_login(self.teacher)
        inbox_res = self.client.get(reverse("chat:inbox"))
        inbox_html = inbox_res.content.decode("utf-8")
        self.assertEqual(inbox_res.status_code, 200)
        self.assertIn("dashboard-content--flush", inbox_html)
        self.assertEqual(inbox_html.count("<main"), 1)
        self.assertIn('<section class="chat-split-main', inbox_html)
        self.assertIn("<title>Messages – English with Teacher_user</title>", inbox_html)

        # Student detail (/messages/<id>/) renders teacher avatar & flush framing
        self.client.force_login(self.student)
        detail_url = reverse(
            "chat:conversation_detail", kwargs={"conversation_id": conv.id}
        )
        student_res = self.client.get(detail_url)
        student_html = student_res.content.decode("utf-8")
        self.assertEqual(student_res.status_code, 200)
        self.assertIn("dashboard-content--flush", student_html)
        self.assertEqual(student_html.count("<main"), 1)
        self.assertNotIn("– </title>", student_html)
        self.assertIn("mary_avatar.jpg", student_html)
        self.assertIn('data-user-timezone="', student_html)

        # Teacher detail renders student avatar & non-nested <section>
        self.client.force_login(self.teacher)
        teacher_res = self.client.get(detail_url)
        teacher_html = teacher_res.content.decode("utf-8")
        self.assertEqual(teacher_res.status_code, 200)
        self.assertIn("dashboard-content--flush", teacher_html)
        self.assertEqual(teacher_html.count("<main"), 1)
        self.assertIn('<section class="chat-split-main', teacher_html)
        self.assertIn("alice_avatar.jpg", teacher_html)

    def test_next_lesson_bar_uses_btn_accent_drops_dashboard_link_and_wires_modal(self):
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        teacher_profile.meeting_link = "https://meet.example.com/room-1"
        teacher_profile.save()

        # Joinable window (starts in 5 minutes)
        now = timezone.now() + timedelta(minutes=5)
        booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=now,
            end_at=now + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.CONFIRMED,
            price=Decimal("30.00"),
        )
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)

        self.client.force_login(self.student)
        url = reverse("chat:conversation_detail", kwargs={"conversation_id": conv.id})
        response = self.client.get(url)
        html = response.content.decode("utf-8")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Join Lesson", html)
        self.assertIn("btn-accent", html)
        self.assertNotIn("btn-success", html)
        self.assertNotIn("View in Dashboard", html)
        self.assertIn('id="lessonDetailModal"', html)
        self.assertIn(f'data-booking-id="{booking.id}"', html)
        self.assertIn("chat-lesson-summary-btn", html)

    def test_recent_popover_requires_authentication(self):
        response = self.client.get(reverse("chat:recent_popover"))
        self.assertEqual(response.status_code, 302)

    def test_recent_popover_student_returns_last_4_messages_without_advancing_watermark(
        self,
    ):
        TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        conv = Conversation.objects.create(student=self.student, teacher=self.teacher)
        for i in range(1, 7):
            sender = self.teacher if i % 2 == 0 else self.student
            send_message(conv, sender=sender, text=f"Msg {i}")

        conv.refresh_from_db()
        # Last message was sent by teacher (i=6), so student has unread messages
        initial_watermark = conv.student_last_read_message_id

        self.client.force_login(self.student)
        response = self.client.get(reverse("chat:recent_popover"))
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)

        self.assertEqual(data["role"], "student")
        self.assertEqual(data["inbox_url"], reverse("chat:inbox"))
        self.assertEqual(len(data["messages"]), 4)
        self.assertEqual(
            [m["text"] for m in data["messages"]], ["Msg 3", "Msg 4", "Msg 5", "Msg 6"]
        )
        self.assertGreater(data["unread_count"], 0)
        for msg in data["messages"]:
            self.assertIn("time_label", msg)
            self.assertIn("sender_name", msg)

        # Must NOT advance student's read watermark
        conv.refresh_from_db()
        self.assertEqual(conv.student_last_read_message_id, initial_watermark)

    def test_recent_popover_teacher_returns_top_5_threads_without_advancing_watermark(
        self,
    ):
        students = []
        convs = []
        for idx in range(6):
            st = User.objects.create_user(
                username=f"popover_student_{idx}",
                email=f"pop{idx}@example.com",
                password="testpassword123",
                role=User.Role.STUDENT,
                first_name=f"Student{idx}",
                last_name="Test",
                is_email_verified=True,
            )
            students.append(st)
            c = Conversation.objects.create(student=st, teacher=self.teacher)
            send_message(c, sender=st, text=f"Hello from student {idx}")
            convs.append(c)

        # Give student 5 a custom profile picture
        students[5].student_profile.profile_picture = "profile_pictures/s5.jpg"
        students[5].student_profile.save()

        self.client.force_login(self.teacher)
        response = self.client.get(reverse("chat:recent_popover"))
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)

        self.assertEqual(data["role"], "teacher")
        self.assertEqual(data["inbox_url"], reverse("chat:inbox"))
        self.assertEqual(len(data["threads"]), 5)
        # Most recent first (student 5 down to student 1)
        self.assertEqual(data["threads"][0]["counterpart_name"], "Student5 Test")
        self.assertIn("s5.jpg", data["threads"][0]["avatar_url"])
        self.assertEqual(data["threads"][0]["unread_count"], 1)
        self.assertEqual(data["threads"][0]["snippet"], "Hello from student 5")
        self.assertIn("time_label", data["threads"][0])
        self.assertEqual(
            data["threads"][0]["url"],
            reverse(
                "chat:conversation_detail", kwargs={"conversation_id": convs[5].id}
            ),
        )

        # Teacher watermark remains 0
        convs[5].refresh_from_db()
        self.assertEqual(convs[5].teacher_last_read_message_id, 0)

    def test_conversation_history_includes_message_type_and_metadata(self):
        teacher_profile, _ = TeacherProfile.objects.get_or_create(
            user=self.teacher,
            defaults={"hourly_rate": Decimal("30.00")},
        )
        now = timezone.now() + timedelta(days=2)
        booking = Booking.objects.create(
            student=self.student,
            teacher=teacher_profile,
            start_at=now,
            end_at=now + timedelta(minutes=50),
            duration_minutes=50,
            lesson_type=Booking.LessonType.REGULAR,
            status=Booking.Status.CONFIRMED,
            price=Decimal("30.00"),
        )
        system_msg = record_booking_event(booking, "booking_confirmed")

        conv = Conversation.objects.get(student=self.student, teacher=self.teacher)
        # Add another message so we can query ?before=
        later_msg = send_message(
            conv, sender=self.student, text="Thank you for confirming!"
        )

        self.client.force_login(self.student)
        history_url = reverse(
            "chat:conversation_history", kwargs={"conversation_id": conv.id}
        )
        response = self.client.get(f"{history_url}?before={later_msg.id}")

        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(len(data["messages"]), 1)
        item = data["messages"][0]
        self.assertEqual(item["id"], system_msg.id)
        self.assertEqual(item["message_type"], "system_event")
        self.assertIn("metadata", item)
        self.assertEqual(item["metadata"]["event_type"], "booking_confirmed")
        self.assertEqual(item["metadata"]["booking_id"], booking.id)
        self.assertIn("is_actionable", item)
        self.assertFalse(item["is_actionable"])
