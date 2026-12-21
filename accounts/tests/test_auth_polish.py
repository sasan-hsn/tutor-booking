from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import User


class AuthPagesPolishTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_login_page_has_warm_subtitle_and_username_placeholder(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email or Username")
        self.assertContains(response, 'placeholder="Enter your email or username"')
        self.assertContains(response, "Welcome back")

    @override_settings(TEACHER_SIGNUP_ENABLED=True)
    def test_signup_pages_have_placeholders_labels_and_helper_text(self):
        student_resp = self.client.get(reverse("accounts:student_signup"))
        self.assertEqual(student_resp.status_code, 200)
        self.assertContains(student_resp, 'placeholder="First name"')
        self.assertContains(student_resp, 'placeholder="Last name (optional)"')
        self.assertContains(student_resp, 'placeholder="name@example.com"')
        self.assertContains(student_resp, 'placeholder="Create a password"')
        self.assertContains(student_resp, "local clock")
        self.assertContains(
            student_resp, f'href="{reverse("portfolio:terms_of_service")}"'
        )
        self.assertContains(
            student_resp, f'href="{reverse("portfolio:privacy_policy")}"'
        )
        self.assertNotContains(student_resp, 'name="username"')
        self.assertNotContains(student_resp, "Confirm password")

        teacher_resp = self.client.get(reverse("accounts:teacher_signup"))
        self.assertEqual(teacher_resp.status_code, 200)
        self.assertContains(teacher_resp, 'placeholder="e.g. sara_ahmadi — no spaces"')
        self.assertContains(teacher_resp, 'placeholder="name@example.com"')
        self.assertContains(teacher_resp, "Confirm password")
        self.assertContains(teacher_resp, "local clock")

    def test_student_signup_failed_post_preserves_selected_timezone(self):
        response = self.client.post(
            reverse("accounts:student_signup"),
            data={
                "first_name": "Sara",
                "last_name": "Ahmadi",
                "email": "not-an-email",
                "timezone": "Asia/Tokyo",
                "password1": "TestingPass123!@#",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<option value="Asia/Tokyo" selected>')

    def test_student_signup_failed_post_with_legacy_alias_renders_canonical_selected(
        self,
    ):
        response = self.client.post(
            reverse("accounts:student_signup"),
            data={
                "first_name": "Sara",
                "email": "not-an-email",
                "timezone": "Asia/Saigon",
                "password1": "TestingPass123!@#",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<option value="Asia/Ho_Chi_Minh" selected>')

    def test_password_reset_form_and_done_copy(self):
        form_resp = self.client.get(reverse("accounts:password_reset"))
        self.assertEqual(form_resp.status_code, 200)
        self.assertContains(form_resp, 'placeholder="name@example.com"')

        done_resp = self.client.get(reverse("accounts:password_reset_done"))
        self.assertEqual(done_resp.status_code, 200)
        self.assertContains(done_resp, "Spam/Promotions")

    def test_password_reset_confirm_has_confirm_password_label(self):
        user = User.objects.create_user(
            username="reset_polish_user",
            email="resetpolish@example.com",
            password="OldPassword123!@#",
        )
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        url = reverse(
            "accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token}
        )
        # Django's PasswordResetConfirmView redirects from token URL to set-password session URL
        response = self.client.get(url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm password")
