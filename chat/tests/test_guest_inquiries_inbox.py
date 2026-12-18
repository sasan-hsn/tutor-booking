import re

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from chat.models import GuestInquiry
from chat.services import create_guest_inquiry
from notifications.models import Notification

User = get_user_model()


class TeacherGuestInquiriesInboxTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.open_inquiry = GuestInquiry.objects.create(
            tenant=self.tenant,
            name="Mei-Ling Wu",
            contact="LINE: meiling_tw",
            topic=GuestInquiry.Topic.ALTERNATIVE_PAYMENT,
            message="Can I pay via bank transfer for a 5-lesson package?",
        )
        self.resolved_inquiry = GuestInquiry.objects.create(
            tenant=self.tenant,
            name="Kenji Sato",
            contact="kenji@example.com",
            topic=GuestInquiry.Topic.GENERAL,
            message="Do you teach business English?",
            is_resolved=True,
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_teacher_messages_shows_guest_inquiries_tab_badge_and_preserves_7_sidebar_links(
        self,
    ):
        response = self.teacher_client.get(reverse("chat:inbox"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        inquiries_url = reverse("chat:guest_inquiries")
        self.assertIn(f'href="{inquiries_url}"', html)
        self.assertIn("Guest Inquiries", html)
        self.assertIn('id="guestInquiriesTabBadge"', html)
        self.assertEqual(response.context["unresolved_guest_inquiry_count"], 1)

        # Topbar unread_chat_count remains strictly for Conversation messages (0 here)
        self.assertEqual(response.context["unread_chat_count"], 0)

        # Teacher sidebar retains its top-level items without adding a Guest Inquiries link
        sidebar_start = html.index('<nav class="sidebar-nav')
        sidebar_end = html.index("</nav>", sidebar_start)
        sidebar_html = html[sidebar_start:sidebar_end]
        sidebar_links = re.findall(r'class="sidebar-link[^"]*"', sidebar_html)
        self.assertEqual(len(sidebar_links), 8)
        self.assertNotIn(f'href="{inquiries_url}"', sidebar_html)

    def test_teacher_can_view_filter_resolve_and_reopen_guest_inquiries(self):
        inquiries_url = reverse("chat:guest_inquiries")

        # Default view shows open inquiries with clean editorial list & pill buttons
        res_open = self.teacher_client.get(inquiries_url)
        self.assertEqual(res_open.status_code, 200)
        self.assertContains(res_open, "guest-inquiries-list")
        self.assertContains(res_open, "guest-inquiry-action-pill is-resolve")
        self.assertContains(res_open, "Mei-Ling Wu")
        self.assertContains(res_open, "Alternative payment")
        self.assertContains(res_open, "Copy: LINE: meiling_tw")
        self.assertNotContains(res_open, "btn-outline-secondary")
        self.assertNotContains(res_open, "guest-inquiry-resolved-tag")
        self.assertNotContains(res_open, "General question")
        self.assertNotContains(res_open, "Kenji Sato")

        # ?status=resolved shows resolved inquiries with Reply via Email link and Reopen pill
        res_resolved = self.teacher_client.get(f"{inquiries_url}?status=resolved")
        self.assertEqual(res_resolved.status_code, 200)
        self.assertContains(res_resolved, "Kenji Sato")
        self.assertContains(res_resolved, "Reply via Email")
        self.assertContains(res_resolved, "guest-inquiry-action-pill is-reopen")
        self.assertContains(res_resolved, 'href="mailto:kenji@example.com"')
        self.assertContains(res_resolved, "guest-inquiry-resolved-tag")
        self.assertNotContains(res_resolved, "Mei-Ling Wu")

        # ?status=all shows both
        res_all = self.teacher_client.get(f"{inquiries_url}?status=all")
        self.assertEqual(res_all.status_code, 200)
        self.assertContains(res_all, "Mei-Ling Wu")
        self.assertContains(res_all, "Kenji Sato")

        # Mark open inquiry as resolved
        toggle_url = reverse(
            "chat:toggle_guest_inquiry_resolved",
            kwargs={"inquiry_id": self.open_inquiry.id},
        )
        post_resolve = self.teacher_client.post(toggle_url)
        self.assertEqual(post_resolve.status_code, 302)
        self.open_inquiry.refresh_from_db()
        self.assertTrue(self.open_inquiry.is_resolved)
        self.assertIsNotNone(self.open_inquiry.resolved_at)
        self.assertEqual(self.open_inquiry.resolved_by, self.teacher_user)

        # Badge count drops to 0 on inbox & inquiries
        res_after = self.teacher_client.get(inquiries_url)
        self.assertEqual(res_after.context["unresolved_guest_inquiry_count"], 0)
        self.assertNotContains(res_after, 'id="guestInquiriesTabBadge"')

        # Reopen inquiry
        post_reopen = self.teacher_client.post(toggle_url)
        self.assertEqual(post_reopen.status_code, 302)
        self.open_inquiry.refresh_from_db()
        self.assertFalse(self.open_inquiry.is_resolved)
        self.assertIsNone(self.open_inquiry.resolved_at)
        self.assertIsNone(self.open_inquiry.resolved_by)

    def test_guest_inquiries_access_control_and_cross_teacher_idor(self):
        inquiries_url = reverse("chat:guest_inquiries")
        toggle_url = reverse(
            "chat:toggle_guest_inquiry_resolved",
            kwargs={"inquiry_id": self.open_inquiry.id},
        )

        # Unauthenticated redirected to login
        self.assertEqual(self.client.get(inquiries_url).status_code, 302)
        self.assertEqual(self.client.post(toggle_url).status_code, 302)

        # Student forbidden (403)
        self.assertEqual(self.student_client.get(inquiries_url).status_code, 403)
        self.assertEqual(self.student_client.post(toggle_url).status_code, 403)

        # Another teacher cannot see or resolve Teacher A's GuestInquiry (IDOR)
        other_teacher = User.objects.create_user(
            username="other_teacher_gi",
            email="other_gi@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        other_client = self.client_class()
        other_client.force_login(other_teacher)

        other_list = other_client.get(inquiries_url)
        self.assertEqual(other_list.status_code, 200)
        self.assertNotContains(other_list, "Mei-Ling Wu")

        other_toggle = other_client.post(toggle_url)
        self.assertEqual(other_toggle.status_code, 404)
        self.open_inquiry.refresh_from_db()
        self.assertFalse(self.open_inquiry.is_resolved)

    def test_resolving_created_guest_inquiry_marks_bell_notification_read(self):
        with self.captureOnCommitCallbacks(execute=True):
            created = create_guest_inquiry(
                tenant=self.tenant,
                name="Sora Takahashi",
                contact="LINE: sora_jp",
                topic=GuestInquiry.Topic.GENERAL,
                message="Hello, are weekday mornings open?",
            )

        notif = Notification.objects.get(
            recipient=self.teacher_user,
            event_type=Notification.EventType.GUEST_INQUIRY_RECEIVED,
            metadata__guest_inquiry_id=created.id,
        )
        self.assertFalse(notif.is_read)

        toggle_url = reverse(
            "chat:toggle_guest_inquiry_resolved",
            kwargs={"inquiry_id": created.id},
        )
        with self.captureOnCommitCallbacks(execute=True):
            res = self.teacher_client.post(toggle_url)
        self.assertEqual(res.status_code, 302)
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
