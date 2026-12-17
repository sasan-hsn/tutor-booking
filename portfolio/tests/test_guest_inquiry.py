import time

from django.core import mail
from django.core.cache import cache
from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from chat.models import GuestInquiry
from chat.services import (
    build_guest_inquiry_timing_token,
    get_total_unread_chat_count,
)
from notifications.models import Notification


class GuestInquirySubmissionTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.teacher_user.email = "mary@example.com"
        self.teacher_user.save(update_fields=["email"])
        self.url = reverse("portfolio:submit_guest_inquiry")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _valid_payload(self, **overrides):
        data = {
            "name": "Alex Chen",
            "contact": "alex@example.com",
            "topic": "general",
            "message": "Hi Mary, do you offer IELTS speaking practice?",
            "website": "",
            "timing_token": build_guest_inquiry_timing_token(
                issued_at=time.time() - 10
            ),
        }
        data.update(overrides)
        return data

    def test_valid_submission_with_email_persists_inquiry_and_emails_teacher_with_reply_to(
        self,
    ):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url,
                self._valid_payload(topic="alternative_payment"),
                REMOTE_ADDR="203.0.113.10",
            )
        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertTrue(payload["success"])

        self.assertEqual(GuestInquiry.objects.count(), 1)
        inquiry = GuestInquiry.objects.first()
        self.assertEqual(inquiry.tenant, self.tenant)
        self.assertEqual(inquiry.name, "Alex Chen")
        self.assertEqual(inquiry.contact, "alex@example.com")
        self.assertEqual(inquiry.topic, GuestInquiry.Topic.ALTERNATIVE_PAYMENT)
        self.assertFalse(inquiry.is_resolved)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["mary@example.com"])
        self.assertEqual(email.reply_to, ["alex@example.com"])
        self.assertIn("Alex Chen", email.body)
        self.assertIn("Alternative payment", email.subject)

        notif = Notification.objects.get(
            recipient=self.teacher_user,
            event_type=Notification.EventType.GUEST_INQUIRY_RECEIVED,
        )
        self.assertFalse(notif.is_read)
        self.assertEqual(notif.title, "New payment inquiry from Alex Chen")
        self.assertEqual(
            notif.action_url, f"{reverse('chat:guest_inquiries')}?status=open"
        )
        self.assertEqual(notif.metadata.get("guest_inquiry_id"), inquiry.id)
        self.assertEqual(get_total_unread_chat_count(self.teacher_user), 0)

        dash_res = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(dash_res.status_code, 200)
        self.assertEqual(dash_res.context["unread_notifications_count"], 1)
        self.assertEqual(dash_res.context["unread_chat_count"], 0)
        self.assertContains(dash_res, "New payment inquiry from Alex Chen")
        self.assertContains(
            dash_res, f'data-action-url="{reverse("chat:guest_inquiries")}?status=open"'
        )

    def test_valid_submission_with_chat_handle_leaves_reply_to_empty(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url,
                self._valid_payload(contact="WeChat: alex_tw_88"),
                REMOTE_ADDR="203.0.113.11",
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(GuestInquiry.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].reply_to, [])
        self.assertIn("WeChat: alex_tw_88", mail.outbox[0].body)
        notif = Notification.objects.get(recipient=self.teacher_user)
        self.assertEqual(notif.title, "New guest inquiry from Alex Chen")
        self.assertEqual(
            notif.action_url, f"{reverse('chat:guest_inquiries')}?status=open"
        )

    def test_teacher_contact_email_fallback_when_user_email_blank(self):
        self.teacher_user.email = ""
        self.teacher_user.save(update_fields=["email"])
        self.teacher.contact_email = "public-contact@example.com"
        self.teacher.save(update_fields=["contact_email"])

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url,
                self._valid_payload(),
                REMOTE_ADDR="203.0.113.12",
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["public-contact@example.com"])

    def test_honeypot_blocks_without_saving_or_emailing(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url,
                self._valid_payload(website="https://spam.example.invalid"),
                REMOTE_ADDR="203.0.113.20",
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GuestInquiry.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_missing_tampered_and_sub_minimum_timing_tokens_block_cleanly(self):
        cases = [
            ("missing", ""),
            ("tampered", "not-a-valid-signed-token"),
            ("too_fast", build_guest_inquiry_timing_token(issued_at=time.time())),
        ]
        for label, token in cases:
            with self.subTest(case=label):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(
                        self.url,
                        self._valid_payload(timing_token=token),
                        REMOTE_ADDR="203.0.113.21",
                    )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(GuestInquiry.objects.count(), 0)
                self.assertEqual(len(mail.outbox), 0)

    def test_rate_limit_enforces_3_per_hour_per_ip_with_ip_isolation(self):
        ip_a = "198.51.100.1"
        ip_b = "198.51.100.2"

        for i in range(3):
            with self.captureOnCommitCallbacks(execute=True):
                res = self.client.post(
                    self.url,
                    self._valid_payload(message=f"Inquiry #{i + 1}"),
                    REMOTE_ADDR=ip_a,
                )
            self.assertEqual(res.status_code, 201)

        self.assertEqual(GuestInquiry.objects.count(), 3)
        self.assertEqual(len(mail.outbox), 3)

        # 4th request from IP A is blocked cleanly without DB save or email
        with self.captureOnCommitCallbacks(execute=True):
            blocked_res = self.client.post(
                self.url,
                self._valid_payload(message="4th burst inquiry"),
                REMOTE_ADDR=ip_a,
            )
        self.assertEqual(blocked_res.status_code, 429)
        self.assertEqual(GuestInquiry.objects.count(), 3)
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(Notification.objects.count(), 3)

        # Request from IP B still succeeds independently
        with self.captureOnCommitCallbacks(execute=True):
            ip_b_res = self.client.post(
                self.url,
                self._valid_payload(message="From IP B"),
                REMOTE_ADDR=ip_b,
            )
        self.assertEqual(ip_b_res.status_code, 201)
        self.assertEqual(GuestInquiry.objects.count(), 4)
        self.assertEqual(len(mail.outbox), 4)

    def test_validation_rejects_missing_required_fields(self):
        response = self.client.post(
            self.url,
            self._valid_payload(name="", message=""),
            REMOTE_ADDR="203.0.113.30",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GuestInquiry.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_display_label_topic_normalizes_to_alternative_payment_choice(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                self.url,
                self._valid_payload(topic="Alternative payment"),
                REMOTE_ADDR="203.0.113.31",
            )
        self.assertEqual(response.status_code, 201)
        inquiry = GuestInquiry.objects.get()
        self.assertEqual(inquiry.topic, GuestInquiry.Topic.ALTERNATIVE_PAYMENT)
