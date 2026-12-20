from decimal import Decimal

from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from packages.models import PackageOffer
from portfolio.models import TeacherProfile


class VisualGuideViewTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("40.00")
        self.teacher.lesson_price_25 = Decimal("22.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save()
        self.tenant.min_topup_amount = Decimal("25.00")
        self.tenant.save(update_fields=["min_topup_amount"])

    def test_guide_url_resolves_and_renders_for_guest_student_and_teacher(self):
        url = reverse("portfolio:visual_guide")
        self.assertEqual(url, "/guide/")

        for label, client in [
            ("guest", self.client),
            ("student", self.student_client),
            ("teacher", self.teacher_client),
        ]:
            with self.subTest(role=label):
                response = client.get(url)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode("utf-8")
                self.assertIn("How to Book a Lesson", html)
                self.assertIn("How to Add Funds", html)
                self.assertIn("How Lesson Packages &amp; Credits Work", html)
                self.assertIn("Available Balance", html)
                self.assertIn("Lesson Package", html)
                self.assertIn("BNB Smart Chain", html)
                self.assertIn("BEP-20", html)
                self.assertIn("40.00", html)
                self.assertIn("22.00", html)
                self.assertIn("5.00", html)
                self.assertIn("25.00", html)
                self.assertIn("Asia/Taipei", html)
                self.assertNotIn("Asia/Tehran", html)
                self.assertNotIn("Don't use USDT?", html)
                self.assertIn("New to USDT?", html)
                self.assertIn("Buy USDT", html)
                self.assertIn("withdrawal fee", html)

    def test_guide_displays_free_trial_and_hides_trial_when_disabled(self):
        self.teacher.trial_price = None
        self.teacher.save(update_fields=["trial_price"])
        free_res = self.client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(free_res.status_code, 200)
        self.assertContains(free_res, "Free trial")

        self.teacher.offers_trial = False
        self.teacher.save(update_fields=["offers_trial"])
        no_trial_res = self.client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(no_trial_res.status_code, 200)
        self.assertNotContains(no_trial_res, "Free trial")

    def test_guide_renders_cleanly_when_no_teacher_profile_exists(self):
        PackageOffer.objects.all().delete()
        Tenant.objects.all().delete()
        TeacherProfile.objects.all().delete()

        response = self.client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "How to Book a Lesson")
        self.assertContains(response, "How to Add Funds")
        self.assertContains(response, "How Lesson Packages &amp; Credits Work")

    def test_guide_clarifies_min_topup_scoping_dust_floor_and_draft_fallback(self):
        self.tenant.min_topup_amount = Decimal("24.00")
        self.tenant.save(update_fields=["min_topup_amount"])
        start_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher_user.username},
        )

        expected_cta = (
            f"Message {self.teacher_user.teacher_profile.display_name} directly"
        )
        guest_res = self.client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(guest_res.status_code, 200)
        guest_html = guest_res.content.decode()
        self.assertIn("$24.00", guest_html)
        self.assertIn("$1.00", guest_html)
        self.assertIn("best direct rate", guest_html.lower())
        self.assertIn("Prefer another payment method?", guest_html)
        self.assertIn(expected_cta, guest_html)
        self.assertIn('href="#contact"', guest_html)
        self.assertIn('data-bs-target="#quickContactModal"', guest_html)
        self.assertIn('data-quick-contact-topic="alternative_payment"', guest_html)
        self.assertNotIn("paypal", guest_html.lower())

        student_res = self.student_client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(student_res.status_code, 200)
        student_html = student_res.content.decode()
        self.assertIn(f'href="{start_url}?draft=', student_html)
        self.assertIn(expected_cta, student_html)

        teacher_res = self.teacher_client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(teacher_res.status_code, 200)
        teacher_html = teacher_res.content.decode()
        self.assertIn("Edit Contact Channels", teacher_html)

    def test_guide_guest_book_ctas_route_to_student_signup(self):
        response = self.client.get(reverse("portfolio:visual_guide"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        expected_href = (
            f"{reverse('accounts:student_signup')}?next={reverse('booking:student_booking')}"
        )
        login_href = (
            f"{reverse('accounts:login')}?next={reverse('booking:student_booking')}"
        )
        self.assertEqual(html.count(f'href="{expected_href}"'), 2)
        self.assertNotIn(f'href="{login_href}"', html)
