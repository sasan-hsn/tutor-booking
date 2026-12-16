from unittest.mock import PropertyMock, patch

from django.test import RequestFactory
from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from packages.models import PackageOffer
from portfolio.context_processors import global_teacher_context
from portfolio.models import TeacherProfile


class GlobalTeacherContextTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.teacher = self.teacher_user.teacher_profile

    def test_whatsapp_link_strips_non_digits(self):
        self.teacher.whatsapp_number = "+1 (555) 123-4567"
        self.teacher.save()

        ctx = global_teacher_context(self.factory.get("/"))
        self.assertEqual(ctx["whatsapp_link"], "https://wa.me/15551234567")

    def test_whatsapp_link_empty_when_blank(self):
        self.teacher.whatsapp_number = ""
        self.teacher.save()

        ctx = global_teacher_context(self.factory.get("/"))
        self.assertEqual(ctx["whatsapp_link"], "")

    def test_whatsapp_link_empty_when_no_teacher(self):
        PackageOffer.objects.all().delete()
        Tenant.objects.all().delete()
        TeacherProfile.objects.all().delete()

        ctx = global_teacher_context(self.factory.get("/"))
        self.assertIsNone(ctx["default_teacher"])
        self.assertEqual(ctx["whatsapp_link"], "")
        self.assertEqual(ctx["brand_title"], "Tutor Booking")

    def test_brand_title_uses_teacher_display_name_with_single_query(self):
        with self.assertNumQueries(1):
            ctx = global_teacher_context(self.factory.get("/"))
        self.assertEqual(
            ctx["brand_title"], f"English with {self.teacher.display_name}"
        )

    def test_brand_title_falls_back_when_display_name_blank(self):
        self.teacher_user.first_name = "Mary"
        self.teacher_user.save(update_fields=["first_name"])

        with patch.object(
            TeacherProfile,
            "display_name",
            new_callable=PropertyMock,
            return_value="   ",
        ):
            ctx = global_teacher_context(self.factory.get("/"))
            self.assertEqual(ctx["brand_title"], "English with Mary")

            self.teacher_user.first_name = "  "
            self.teacher_user.save(update_fields=["first_name"])
            ctx_empty = global_teacher_context(self.factory.get("/"))
            self.assertEqual(ctx_empty["brand_title"], "Tutor Booking")

    def test_brand_title_renders_across_landing_and_dashboard_bases(self):
        expected = f"English with {self.teacher.display_name}"
        landing_resp = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(landing_resp.status_code, 200)
        self.assertEqual(landing_resp.context["brand_title"], expected)
        self.assertContains(landing_resp, expected)

        dash_resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertEqual(dash_resp.context["brand_title"], expected)
        self.assertContains(dash_resp, expected)


class FooterConsistencyTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.contact_email = "tutor@example.com"
        self.teacher.whatsapp_number = "+98 912-345-6789"
        self.teacher.telegram_username = "tutor_tg"
        self.teacher.instagram_username = "tutor_ig"
        self.teacher.save()

    def test_footer_social_links_and_quick_links_render_across_public_and_auth_pages(
        self,
    ):
        urls = [
            reverse("portfolio:landing_page"),
            reverse("accounts:login"),
            reverse("accounts:student_signup"),
            reverse("accounts:password_reset"),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'href="mailto:tutor@example.com"')
                self.assertContains(response, 'href="https://wa.me/989123456789"')
                self.assertContains(response, 'href="https://t.me/tutor_tg"')
                self.assertContains(response, 'href="https://instagram.com/tutor_ig"')
                self.assertContains(response, 'href="/#about"')
                self.assertContains(response, 'href="/#how-it-works"')
                self.assertContains(response, 'href="/#rates"')
                self.assertContains(response, 'href="/guide/"')
                self.assertContains(response, "Visual Guide")
                self.assertContains(response, 'href="/#contact"')

    def test_footer_omits_whatsapp_link_when_number_blank(self):
        self.teacher.whatsapp_number = ""
        self.teacher.save()

        for url in [reverse("portfolio:landing_page"), reverse("accounts:login")]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "https://wa.me/")
                self.assertNotContains(response, 'aria-label="WhatsApp"')
                self.assertContains(response, 'href="mailto:tutor@example.com"')

    def test_footer_renders_terms_and_privacy_links_across_public_and_auth_pages(self):
        terms_url = reverse("portfolio:terms_of_service")
        privacy_url = reverse("portfolio:privacy_policy")
        for url in [
            reverse("portfolio:landing_page"),
            reverse("portfolio:visual_guide"),
            terms_url,
            privacy_url,
            reverse("accounts:login"),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'href="{terms_url}"')
                self.assertContains(response, f'href="{privacy_url}"')
