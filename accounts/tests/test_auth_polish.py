from django.contrib.auth.tokens import default_token_generator
from django.test import TestCase
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import User


class AuthPagesPolishTests(TestCase):
    def test_login_page_has_warm_subtitle_and_username_placeholder(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'placeholder="Enter your username"')
        self.assertContains(response, "Welcome back")

    def test_signup_pages_have_placeholders_labels_and_helper_text(self):
        for url_name in ["accounts:student_signup", "accounts:teacher_signup"]:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response, 'placeholder="e.g. sara_ahmadi — no spaces"'
                )
                self.assertContains(response, 'placeholder="name@example.com"')
                self.assertContains(response, "Confirm password")
                self.assertContains(response, "local clock")

    def test_student_signup_failed_post_preserves_selected_timezone(self):
        response = self.client.post(
            reverse("accounts:student_signup"),
            data={
                "username": "sara_ahmadi",
                "email": "not-an-email",
                "timezone": "Asia/Tokyo",
                "password1": "TestingPass123!@#",
                "password2": "TestingPass123!@#",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<option value="Asia/Tokyo" selected>')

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
