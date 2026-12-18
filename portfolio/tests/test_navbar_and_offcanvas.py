from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from accounts.tests.base import RoleTestCase
from booking.models import Booking, Review


class LandingNavbarAndOffcanvasTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_guest_navbar_and_offcanvas_links(self):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "navbar-expand-lg")
        self.assertContains(response, 'data-bs-toggle="offcanvas"')
        self.assertContains(response, 'id="landingNavOffcanvas"')

        for anchor in ["/#about", "/#how-it-works", "/#rates", "/#contact"]:
            self.assertContains(response, f'href="{anchor}"')

        # No reviews -> /#testimonials hidden
        self.assertNotContains(response, 'href="/#testimonials"')

        # Guest auth actions
        self.assertContains(response, f'href="{reverse("accounts:login")}"')
        self.assertContains(response, f'href="{reverse("accounts:student_signup")}"')

    def test_navbar_shows_testimonials_link_when_approved_reviews_exist(self):
        now = timezone.now()
        booking = Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now - timedelta(days=2),
            end_at=now - timedelta(days=2) + timedelta(minutes=50),
            duration_minutes=50,
            status=Booking.Status.COMPLETED,
            price=Decimal("20.00"),
        )
        Review.objects.create(
            booking=booking,
            student=self.student_user,
            rating=5,
            comment="Great lessons!",
            is_approved=True,
        )

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/#testimonials"')

    def test_student_navbar_dropdown_matches_sidebar_destinations(self):
        self.client.force_login(self.student_user)
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)

        expected_urls = [
            reverse("booking:student_dashboard"),
            reverse("booking:student_booking"),
            reverse("packages:student_packages"),
            reverse("wallet:student_wallet"),
            reverse("chat:inbox"),
            reverse("accounts:profile_settings"),
            reverse("accounts:logout"),
        ]
        for url in expected_urls:
            self.assertContains(response, url)

        for label in [
            "Dashboard",
            "Book a Lesson",
            "My Packages",
            "Wallet",
            "Messages",
            "Settings",
            "Log out",
        ]:
            self.assertContains(response, label)

    def test_teacher_navbar_dropdown_matches_teacher_destinations(self):
        self.client.force_login(self.teacher_user)
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)

        expected_urls = [
            reverse("booking:teacher_dashboard"),
            reverse("booking:teacher_calendar"),
            reverse("booking:student_management"),
            reverse("portfolio:teacher_analytics"),
            reverse("portfolio:teacher_settings_account"),
            reverse("accounts:logout"),
        ]
        for url in expected_urls:
            self.assertContains(response, url)

        for label in [
            "Dashboard",
            "Calendar",
            "Students",
            "Analytics",
            "Settings",
            "Log out",
        ]:
            self.assertContains(response, label)

    def test_favicon_and_apple_touch_icon_render_across_public_and_dashboard_layouts(
        self,
    ):
        cases = [
            (self.client, "portfolio:landing_page"),
            (self.client, "portfolio:visual_guide"),
            (self.client, "accounts:login"),
            (self.student_client, "booking:student_dashboard"),
            (self.teacher_client, "booking:teacher_dashboard"),
        ]
        for client, url_name in cases:
            with self.subTest(url_name=url_name):
                response = client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                html = response.content.decode("utf-8")
                self.assertIn('rel="icon"', html)
                self.assertIn("images/favicon.svg", html)
                self.assertIn("images/favicon-32x32.png", html)
                self.assertIn('rel="apple-touch-icon"', html)
                self.assertIn("images/apple-touch-icon.png", html)

    def test_visual_guide_omitted_from_desktop_navbar_but_present_in_offcanvas_footer_and_how_it_works(
        self,
    ):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        guide_url = reverse("portfolio:visual_guide")

        offcanvas_start = html.index('id="landingNavOffcanvas"')
        main_start = html.index("<main ")
        footer_start = html.index("<footer ")
        desktop_nav_html = html[:offcanvas_start]
        offcanvas_html = html[offcanvas_start:main_start]
        footer_html = html[footer_start:]

        self.assertNotIn(f'href="{guide_url}"', desktop_nav_html)
        self.assertIn(f'href="{guide_url}"', offcanvas_html)
        self.assertIn("Visual Guide", offcanvas_html)
        self.assertIn('id="howItWorksGuideLink"', html)
        self.assertIn(f'href="{guide_url}"', footer_html)
        self.assertIn("Visual Guide", footer_html)
