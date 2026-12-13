import re
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from notifications.models import Notification

User = get_user_model()


class DashboardNotificationUITests(RoleTestCase):
    def assert_bottom_right_toast_container(self, content):
        self.assertIn('id="notificationToastContainer"', content)
        self.assertIn("notification-toast-container", content)
        self.assertIn("bottom-0 end-0", content)
        self.assertNotIn("top-0 end-0", content)

    def test_dashboard_renders_bell_badge_dropdown_and_empty_state_when_no_notifications(
        self,
    ):
        url = reverse("booking:student_dashboard")
        response = self.student_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        # Bell button & badge
        self.assertIn('id="notificationDropdownBtn"', content)
        self.assertIn('id="notificationBadge"', content)
        self.assertIn("d-none", content)  # 0 unread -> badge is hidden with d-none
        self.assertIn('id="notificationBadgeCount"', content)
        self.assertIn("0", content)

        # Dropdown header
        self.assertIn('id="notificationDropdownMenu"', content)
        self.assertIn('id="notificationDropdownCountBadge"', content)
        self.assertIn("0 unread", content)
        self.assertIn('id="markAllReadBtn"', content)
        self.assertIn("disabled", content)
        mark_all_match = re.search(r'<button[^>]*id="markAllReadBtn"[^>]*>', content)
        self.assertIsNotNone(mark_all_match)
        self.assertIn("d-none", mark_all_match.group(0))

        # Empty state
        self.assertIn('id="noNotificationsMessage"', content)
        self.assertIn("No notifications yet", content)

        # Toast container & script
        self.assert_bottom_right_toast_container(content)
        self.assertIn("notifications.js", content)

    def test_dashboard_renders_unread_badge_and_notification_items(self):
        notif1 = Notification.objects.create(
            recipient=self.student_user,
            event_type=Notification.EventType.BOOKING_CONFIRMED,
            title="Lesson Confirmed",
            message="Your lesson with Mary is confirmed.",
            action_url="/dashboard/student/",
            is_read=False,
            level=Notification.Level.SUCCESS,
        )
        notif2 = Notification.objects.create(
            recipient=self.student_user,
            event_type=Notification.EventType.BOOKING_CANCELLED,
            title="Lesson Cancelled",
            message="Your lesson was cancelled.",
            action_url="/dashboard/student/calendar/",
            is_read=True,
            level=Notification.Level.WARNING,
        )
        Notification.objects.filter(pk=notif2.pk).update(
            created_at=timezone.now() - timedelta(days=3)
        )

        url = reverse("booking:student_dashboard")
        response = self.student_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        # Badge shows unread count (1) and is not hidden with d-none
        self.assertIn('id="notificationBadge"', content)
        self.assertIn(">1</span>", content)
        self.assertIn("1 unread", content)

        mark_all_match = re.search(r'<button[^>]*id="markAllReadBtn"[^>]*>', content)
        self.assertIsNotNone(mark_all_match)
        self.assertNotIn("d-none", mark_all_match.group(0))

        # Compact relative timestamp rendered ("3d ago")
        self.assertIn("3d ago", content)

        # Items rendered
        self.assertIn(f'data-id="{notif1.id}"', content)
        self.assertIn('data-action-url="/dashboard/student/"', content)
        self.assertIn("notification-unread", content)
        self.assertIn("notification-dot", content)
        self.assertIn("Lesson Confirmed", content)
        self.assertIn("Lesson Cancelled", content)
        self.assertNotIn("No notifications yet", content)

    def test_teacher_dashboard_also_renders_notification_components(self):
        url = reverse("booking:teacher_dashboard")
        response = self.teacher_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        self.assertIn('id="notificationDropdownBtn"', content)
        self.assertIn('id="notificationBadge"', content)
        self.assert_bottom_right_toast_container(content)
        self.assertIn("notifications.js", content)

    def test_authenticated_landing_page_renders_bottom_right_toast_container(self):
        url = reverse("portfolio:landing_page")
        response = self.student_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        self.assert_bottom_right_toast_container(content)
        self.assertIn("notifications.js", content)

    def test_topbar_renders_chat_inbox_icon_and_hidden_badge_when_zero_unread(self):
        url = reverse("booking:student_dashboard")
        response = self.student_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        # Chat inbox button linking to /messages/
        self.assertIn('id="chatInboxBtn"', content)
        self.assertIn('href="/messages/"', content)
        self.assertIn("bi-chat-dots", content)
        self.assertIn('id="chatBadge"', content)
        self.assertIn('id="chatBadgeCount"', content)
        # Should be hidden with d-none when 0
        self.assertIn(
            'class="topbar-icon-badge badge rounded-pill bg-danger d-none"',
            content,
        )

    def test_topbar_renders_chat_inbox_badge_visible_when_unread(self):
        from chat.services import get_or_create_conversation, send_message

        conv, _ = get_or_create_conversation(self.student_user, self.teacher_user)
        send_message(conv, sender=self.teacher_user, text="Hey student!")

        url = reverse("booking:student_dashboard")
        response = self.student_client.get(url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode("utf-8")

        self.assertIn('id="chatBadge"', content)
        self.assertIn('id="chatBadgeCount">1</span>', content)
        # Ensure d-none is NOT in chatBadge when unread > 0
        self.assertIn(
            'class="topbar-icon-badge badge rounded-pill bg-danger "',
            content,
        )

    def test_topbar_renders_quick_message_popover_dropdown_for_student_and_teacher(
        self,
    ):
        student_res = self.student_client.get(reverse("booking:student_dashboard"))
        student_html = student_res.content.decode("utf-8")
        self.assertIn('id="chatPopoverContainer"', student_html)
        self.assertIn('id="chatPopoverMenu"', student_html)
        self.assertIn('data-popover-url="/messages/recent-popover/"', student_html)
        self.assertIn("Open full chat", student_html)
        popover_chunk = student_html.split('id="chatPopoverMenu"')[1].split(
            'id="notificationDropdownContainer"'
        )[0]
        self.assertNotIn("<input", popover_chunk)
        self.assertNotIn("<textarea", popover_chunk)
        self.assertNotIn("<form", popover_chunk)

        teacher_res = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        teacher_html = teacher_res.content.decode("utf-8")
        self.assertIn('id="chatPopoverMenu"', teacher_html)
        self.assertIn("Open Messages", teacher_html)
