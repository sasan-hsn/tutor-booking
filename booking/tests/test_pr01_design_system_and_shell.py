from pathlib import Path

from django.conf import settings
from django.urls import reverse

from accounts.tests.base import RoleTestCase
from chat.models import Conversation


class DashboardShellSidebarAndTopbarTests(RoleTestCase):
    """PR-01 (#371): Dashboard sidebar Settings links and unclipped topbar badges."""

    def _extract_sidebar_nav(self, html: str) -> str:
        import re

        match = re.search(
            r'<nav[^>]*class="[^"]*\bsidebar-nav\b[^"]*"[^>]*>(.*?)</nav>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match, "Expected <nav class='sidebar-nav'> in dashboard HTML"
        )
        return match.group(1)

    def test_student_sidebar_renders_seven_items_including_settings_and_separate_wallet_packages(
        self,
    ):
        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)

        sidebar_html = self._extract_sidebar_nav(response.content.decode("utf-8"))
        expected_links = [
            reverse("booking:student_dashboard"),
            reverse("chat:inbox"),
            reverse("booking:student_booking"),
            reverse("booking:student_calendar"),
            reverse("packages:student_packages"),
            reverse("wallet:student_wallet"),
            reverse("accounts:profile_settings"),
        ]
        for url in expected_links:
            self.assertIn(f'href="{url}"', sidebar_html)

        self.assertEqual(sidebar_html.count("sidebar-link"), 7)
        self.assertIn("My Packages", sidebar_html)
        self.assertIn("Wallet", sidebar_html)
        self.assertIn("Settings", sidebar_html)

    def test_student_settings_sidebar_link_is_active_on_profile_settings(self):
        response = self.student_client.get(reverse("accounts:profile_settings"))
        self.assertEqual(response.status_code, 200)
        settings_url = reverse("accounts:profile_settings")
        sidebar_html = self._extract_sidebar_nav(response.content.decode("utf-8"))
        self.assertRegex(
            sidebar_html,
            rf'<a[^>]*href="{settings_url}"[^>]*class="sidebar-link[^"]*active"',
        )

    def test_teacher_sidebar_renders_eight_items_including_analytics_and_settings(self):
        response = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(response.status_code, 200)

        sidebar_html = self._extract_sidebar_nav(response.content.decode("utf-8"))
        expected_links = [
            reverse("booking:teacher_dashboard"),
            reverse("chat:inbox"),
            reverse("booking:student_management"),
            reverse("booking:teacher_calendar"),
            reverse("packages:teacher_packages"),
            reverse("payments:teacher_finance"),
            reverse("portfolio:teacher_analytics"),
            reverse("portfolio:teacher_settings_account"),
        ]
        for url in expected_links:
            self.assertIn(f'href="{url}"', sidebar_html)

        self.assertEqual(sidebar_html.count("sidebar-link"), 8)
        self.assertIn("Analytics", sidebar_html)
        self.assertIn("Settings", sidebar_html)

    def test_teacher_settings_sidebar_link_is_active_across_all_settings_tabs(self):
        settings_url = reverse("portfolio:teacher_settings_account")
        for url_name in (
            "portfolio:teacher_settings_account",
            "portfolio:teacher_settings_portfolio",
            "portfolio:teacher_settings_booking",
        ):
            response = self.teacher_client.get(reverse(url_name))
            self.assertEqual(response.status_code, 200)
            sidebar_html = self._extract_sidebar_nav(response.content.decode("utf-8"))
            self.assertRegex(
                sidebar_html,
                rf'<a[^>]*href="{settings_url}"[^>]*class="sidebar-link[^"]*active"',
            )

    def test_topbar_badges_use_non_clipping_positioning(self):
        response = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("topbar-icon-badge", html)
        self.assertNotIn("top-0 start-100 translate-middle", html)


class ChatCssConsolidationTests(RoleTestCase):
    """PR-01 (#371): Inline chat <style> blocks moved into static/css/style.css."""

    def setUp(self):
        super().setUp()
        self.conversation = Conversation.objects.create(
            student=self.student_user,
            teacher=self.teacher_user,
        )

    def test_teacher_inbox_has_no_inline_style_tag(self):
        response = self.teacher_client.get(reverse("chat:inbox"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<style>")

    def test_conversation_detail_has_no_inline_style_tag_for_both_roles(self):
        url = reverse(
            "chat:conversation_detail",
            kwargs={"conversation_id": self.conversation.id},
        )
        for client in (self.teacher_client, self.student_client):
            response = client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "<style>")


class DesignSystemCssTokenTests(RoleTestCase):
    """PR-01 (#371): Verify static/css/style.css token baseline and consolidated rules."""

    def test_style_css_declares_required_tokens_and_consolidated_rules(self):
        css_path = Path(settings.BASE_DIR) / "static" / "css" / "style.css"
        css = css_path.read_text(encoding="utf-8")

        for token in (
            "--radius-xs:",
            "--radius-sm:",
            "--radius-md:",
            "--radius-lg:",
            "--radius-full:",
            "--z-topbar:",
            "--z-dropdown:",
            "--z-toast:",
        ):
            self.assertIn(token, css)

        self.assertIn(".btn-accent:disabled", css)
        self.assertIn(".chat-split-layout", css)
        self.assertIn(".chat-container", css)
        self.assertIn(".topbar-icon-badge", css)
        self.assertNotIn("#1e3a8a", css)
        self.assertNotIn("rgba(44, 95, 124", css)
        self.assertNotIn("rgba(245, 158, 11", css)
