from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from accounts.models import Tenant, User
from accounts.tokens import (
    email_change_revocation_token_generator,
    email_change_token_generator,
    email_verification_token_generator,
)
from portfolio.models import TeacherProfile


class SignupViewTestCase(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_signup_creates_authenticated_student(self):
        response = self.client.post(
            reverse("accounts:student_signup"),
            {
                "first_name": "New",
                "last_name": "Student",
                "email": "newstudent@example.com",
                "password1": "ComplexPass123",
                "timezone": "Asia/Saigon",
            },
        )
        user = response.wsgi_request.user
        self.assertTrue(user.is_authenticated)
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertEqual(user.username, "new_student")
        self.assertEqual(user.timezone, "Asia/Ho_Chi_Minh")
        self.assertTrue(hasattr(user, "student_profile"))

    def test_signup_ignores_injected_role_field(self):
        self.client.post(
            reverse("accounts:student_signup"),
            {
                "first_name": "Sneaky",
                "email": "sneaky@example.com",
                "password1": "ComplexPass123",
                "timezone": "UTC",
                "role": "teacher",
            },
        )
        user = User.objects.get(email="sneaky@example.com")
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertEqual(user.username, "sneaky")

    def test_signup_page_preserves_valid_next_in_login_link_and_drops_unsafe_next(
        self,
    ):
        response = self.client.get(
            reverse("accounts:student_signup"), {"next": "/packages/my/"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="{reverse("accounts:login")}?next=%2Fpackages%2Fmy%2F"',
        )
        self.assertContains(
            response, '<input type="hidden" name="next" value="/packages/my/">'
        )

        unsafe_response = self.client.get(
            reverse("accounts:student_signup"), {"next": "https://evil.com"}
        )
        self.assertEqual(unsafe_response.status_code, 200)
        self.assertContains(unsafe_response, f'href="{reverse("accounts:login")}"')
        self.assertNotContains(unsafe_response, "https://evil.com")

    def test_signup_renders_streamlined_fields_and_timezone_pill_without_username_or_confirm(
        self,
    ):
        response = self.client.get(reverse("accounts:student_signup"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="first_name"')
        self.assertContains(response, 'name="last_name"')
        self.assertContains(response, 'name="email"')
        self.assertContains(response, 'name="password1"')
        self.assertContains(response, 'name="timezone"')
        self.assertContains(response, "data-timezone-pill")
        self.assertContains(response, 'id="timezone-aliases-data"')
        self.assertNotContains(response, 'name="username"')
        self.assertNotContains(response, 'name="password2"')


class LoginViewTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.student = User.objects.create_user(
            username="student1", password="testpass123", role=User.Role.STUDENT
        )
        self.teacher = User.objects.create_user(
            username="teacher1", password="testpass123", role=User.Role.TEACHER
        )

    def tearDown(self):
        super().tearDown()
        cache.clear()

    def test_student_login_authenticates_and_redirects(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
        )
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.role, User.Role.STUDENT)
        self.assertRedirects(response, reverse("booking:student_dashboard"))

    def test_teacher_login_authenticates_and_redirects(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "teacher1",
                "password": "testpass123",
            },
        )
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertEqual(response.wsgi_request.user.role, User.Role.TEACHER)
        self.assertRedirects(response, reverse("booking:teacher_dashboard"))

    def test_student_and_teacher_can_login_with_case_insensitive_email(self):
        student = User.objects.create_user(
            username="sara_email_login",
            email="sara.email@example.com",
            password="testpass123",
            role=User.Role.STUDENT,
        )
        teacher = User.objects.create_user(
            username="teacher_email_login",
            email="teacher.email@example.com",
            password="testpass123",
            role=User.Role.TEACHER,
        )

        resp_student = self.client.post(
            reverse("accounts:login"),
            {"username": "  Sara.Email@Example.COM ", "password": "testpass123"},
        )
        self.assertEqual(resp_student.wsgi_request.user, student)
        self.assertRedirects(resp_student, reverse("booking:student_dashboard"))

        self.client.logout()
        resp_teacher = self.client.post(
            reverse("accounts:login"),
            {"username": "TEACHER.EMAIL@EXAMPLE.COM", "password": "testpass123"},
        )
        self.assertEqual(resp_teacher.wsgi_request.user, teacher)
        self.assertRedirects(resp_teacher, reverse("booking:teacher_dashboard"))

    def test_login_rate_limiting_normalizes_email_and_username_for_same_account(self):
        User.objects.create_user(
            username="sara_rate",
            email="sara.rate@example.com",
            password="testpass123",
            role=User.Role.STUDENT,
        )
        for _ in range(3):
            resp = self.client.post(
                reverse("accounts:login"),
                {"username": "  Sara.Rate@Example.COM ", "password": "wrong"},
            )
            self.assertEqual(resp.status_code, 200)
        for _ in range(2):
            resp = self.client.post(
                reverse("accounts:login"),
                {"username": "SARA_RATE", "password": "wrong"},
            )
            self.assertEqual(resp.status_code, 200)

        with patch("django.contrib.auth.authenticate") as mock_auth:
            locked = self.client.post(
                reverse("accounts:login"),
                {"username": "sara.rate@example.com", "password": "testpass123"},
            )
            self.assertEqual(locked.status_code, 429)
            self.assertIn("Retry-After", locked.headers)
            mock_auth.assert_not_called()

    def test_login_rate_limiting_resets_after_email_login_success(self):
        User.objects.create_user(
            username="sara_reset",
            email="sara.reset@example.com",
            password="testpass123",
            role=User.Role.STUDENT,
        )
        for _ in range(4):
            self.client.post(
                reverse("accounts:login"),
                {"username": "sara.reset@example.com", "password": "wrong"},
            )
        success_resp = self.client.post(
            reverse("accounts:login"),
            {"username": "SARA.RESET@EXAMPLE.COM", "password": "testpass123"},
        )
        self.assertRedirects(success_resp, reverse("booking:student_dashboard"))
        self.client.logout()

        retry_resp = self.client.post(
            reverse("accounts:login"),
            {"username": "sara.reset@example.com", "password": "wrong"},
        )
        self.assertEqual(retry_resp.status_code, 200)

    def test_login_preserves_valid_next_in_signup_link_and_drops_unsafe_next(self):
        resp = self.client.get(reverse("accounts:login"), {"next": "/booking/"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, f'href="{reverse("accounts:student_signup")}?next=%2Fbooking%2F"'
        )
        self.assertContains(resp, '<input type="hidden" name="next" value="/booking/">')

        unsafe_resp = self.client.get(
            reverse("accounts:login"), {"next": "https://evil.com"}
        )
        self.assertEqual(unsafe_resp.status_code, 200)
        self.assertContains(unsafe_resp, f'href="{reverse("accounts:student_signup")}"')
        self.assertNotContains(unsafe_resp, "https://evil.com")

    def test_login_page_renders_clean_without_error_alert(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertFalse(form.non_field_errors())
        self.assertNotContains(response, "alert alert-danger")

    def test_invalid_credentials_not_authenticated(self):
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)
        form = response.context["form"]
        self.assertTrue(form.non_field_errors())
        self.assertContains(response, "alert alert-danger")
        self.assertContains(response, "Please enter a correct")

    def test_login_rate_limiting_locks_out_on_sixth_attempt(self):
        for i in range(5):
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )
            self.assertEqual(
                response.status_code, 200, f"Attempt {i+1} should return 200"
            )

        # 6th attempt should be rejected with 429 Too Many Requests
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response.headers)
        retry_after = int(response["Retry-After"])
        self.assertGreater(retry_after, 0)
        self.assertLessEqual(retry_after, 300)
        self.assertContains(response, "alert alert-danger", status_code=429)
        self.assertContains(response, "Too many failed login attempts", status_code=429)
        self.assertContains(response, "minute", status_code=429)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_pre_auth_short_circuit_prevents_password_hashing(self):
        for _ in range(5):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )

        # During lockout, authenticate() should never be invoked
        with patch("django.contrib.auth.authenticate") as mock_auth:
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "testpass123",
                },
            )
            self.assertEqual(response.status_code, 429)
            mock_auth.assert_not_called()

    def test_passive_rejection_does_not_extend_lockout(self):
        with patch("time.time", return_value=1000.0):
            for _ in range(5):
                self.client.post(
                    reverse("accounts:login"),
                    {
                        "username": "student1",
                        "password": "wrongpassword",
                    },
                )

        with patch("time.time", return_value=1050.0):
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response["Retry-After"], "250")

        # Checking at t=1100 should show remaining 200s, proving cooldown was not reset to 300s
        with patch("time.time", return_value=1100.0):
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response["Retry-After"], "200")

    def test_successful_login_resets_rate_limit(self):
        for _ in range(4):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )

        # 5th attempt is valid -> authenticates and clears counter
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
        )
        self.assertRedirects(response, reverse("booking:student_dashboard"))

        # Subsequent failed attempt is allowed as attempt 1 (200, not 429)
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
        )
        self.assertEqual(response.status_code, 200)

    def test_ip_isolation_allows_login_from_different_ip(self):
        # 5 failed attempts from IP A
        for _ in range(5):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR="198.51.100.1",
            )

        # IP A is locked out
        response_ip_a = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
            REMOTE_ADDR="198.51.100.1",
        )
        self.assertEqual(response_ip_a.status_code, 429)

        # IP B can log in successfully with valid credentials
        response_ip_b = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
            REMOTE_ADDR="198.51.100.2",
        )
        self.assertRedirects(response_ip_b, reverse("booking:student_dashboard"))

    def test_username_normalization_applies_across_case_and_whitespace(self):
        for _ in range(2):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": "  student1  ",
                    "password": "wrongpassword",
                },
            )
        for _ in range(3):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": "STUDENT1",
                    "password": "wrongpassword",
                },
            )

        # 6th attempt with lowercase normalized username is locked out
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
        )
        self.assertEqual(response.status_code, 429)

    def test_login_fails_open_when_cache_backend_errors(self):
        # Simulate Redis ResponseError: unknown command `HELLO` or connectivity crash
        with patch.object(
            cache, "get", side_effect=Exception("unknown command `HELLO`")
        ):
            # Valid login should succeed without 500
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "testpass123",
                },
            )
            self.assertRedirects(response, reverse("booking:student_dashboard"))
            self.assertTrue(response.wsgi_request.user.is_authenticated)

        with (
            patch.object(
                cache, "get", side_effect=Exception("unknown command `HELLO`")
            ),
            patch.object(
                cache, "set", side_effect=Exception("unknown command `HELLO`")
            ),
        ):
            # Invalid login should return 200 with invalid credentials message, not 500
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "wrongpassword",
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Please enter a correct")

    def test_global_ip_rate_limiting_locks_out_on_twenty_first_attempt_across_multiple_users(
        self,
    ):
        client_ip = "198.51.100.99"
        for i in range(20):
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": f"sprayed_user_{i}",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR=client_ip,
            )
            self.assertEqual(
                response.status_code, 200, f"Attempt {i+1} should return 200"
            )

        # 21st attempt across different username from the same IP is locked out
        response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
            REMOTE_ADDR=client_ip,
        )
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response.headers)
        retry_after = int(response["Retry-After"])
        self.assertGreater(retry_after, 0)
        self.assertLessEqual(retry_after, 900)
        self.assertContains(response, "alert alert-danger", status_code=429)
        self.assertContains(response, "Too many failed login attempts", status_code=429)
        self.assertContains(response, "15 minutes", status_code=429)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_global_ip_lockout_pre_auth_short_circuit_prevents_password_hashing(self):
        client_ip = "198.51.100.99"
        for i in range(20):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": f"sprayed_user_{i}",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR=client_ip,
            )

        with patch("django.contrib.auth.authenticate") as mock_auth:
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "testpass123",
                },
                REMOTE_ADDR=client_ip,
            )
            self.assertEqual(response.status_code, 429)
            mock_auth.assert_not_called()

    def test_global_ip_lockout_structured_security_logging(self):
        client_ip = "198.51.100.99"
        for i in range(20):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": f"sprayed_user_{i}",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR=client_ip,
            )

        with self.assertLogs("accounts.rate_limiting", level="WARNING") as cm:
            response = self.client.post(
                reverse("accounts:login"),
                {
                    "username": "student1",
                    "password": "SuperSecretPasswordNeverLog123!",
                },
                REMOTE_ADDR=client_ip,
            )
            self.assertEqual(response.status_code, 429)

        self.assertIn(client_ip, cm.output[0])
        self.assertIn("student1", cm.output[0])
        self.assertIn("ip_ceiling", cm.output[0])
        self.assertNotIn("SuperSecretPasswordNeverLog123!", cm.output[0])

    def test_global_ip_lockout_allows_different_ip(self):
        ip_a = "198.51.100.99"
        ip_b = "198.51.100.100"

        for i in range(20):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": f"sprayed_user_{i}",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR=ip_a,
            )

        # IP A is locked out
        response_ip_a = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
            REMOTE_ADDR=ip_a,
        )
        self.assertEqual(response_ip_a.status_code, 429)

        # IP B can log in successfully with valid credentials
        response_ip_b = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
            REMOTE_ADDR=ip_b,
        )
        self.assertRedirects(response_ip_b, reverse("booking:student_dashboard"))

    def test_successful_login_does_not_reset_global_ip_ceiling(self):
        client_ip = "198.51.100.99"
        # 19 failed attempts across sprayed usernames
        for i in range(19):
            self.client.post(
                reverse("accounts:login"),
                {
                    "username": f"sprayed_user_{i}",
                    "password": "wrongpassword",
                },
                REMOTE_ADDR=client_ip,
            )

        # 20th attempt: legitimate user logs in successfully
        valid_response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "testpass123",
            },
            REMOTE_ADDR=client_ip,
        )
        self.assertRedirects(valid_response, reverse("booking:student_dashboard"))

        # Log out
        self.client.logout()

        # Another failed attempt from the same IP (makes total IP failures = 20)
        fail_response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "student1",
                "password": "wrongpassword",
            },
            REMOTE_ADDR=client_ip,
        )
        self.assertEqual(fail_response.status_code, 200)

        # 21st attempt is now locked out because IP ceiling was NOT cleared by successful login
        blocked_response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "other_student",
                "password": "wrongpassword",
            },
            REMOTE_ADDR=client_ip,
        )
        self.assertEqual(blocked_response.status_code, 429)


class LogoutViewTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="logouttest", password="testpass123", role=User.Role.STUDENT
        )

    def test_logout_clears_session(self):
        self.client.login(username="logouttest", password="testpass123")
        response = self.client.post(reverse("accounts:logout"))
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_logout_via_get_does_not_log_out(self):
        self.client.login(username="logouttest", password="testpass123")
        response = self.client.get(reverse("accounts:logout"))
        self.assertEqual(response.status_code, 405)

        self.assertIn("_auth_user_id", self.client.session)


class TeacherSignUpViewTestCase(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_teacher_signup_is_closed_by_default(self):
        get_resp = self.client.get(reverse("accounts:teacher_signup"))
        self.assertEqual(get_resp.status_code, 403)
        self.assertContains(get_resp, "Teacher Sign Up Closed", status_code=403)
        self.assertNotContains(get_resp, 'id="signupForm"', status_code=403)

        post_resp = self.client.post(
            reverse("accounts:teacher_signup"),
            {
                "username": "blocked_teacher",
                "email": "blocked@example.com",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "timezone": "UTC",
            },
        )
        self.assertEqual(post_resp.status_code, 403)
        self.assertFalse(User.objects.filter(username="blocked_teacher").exists())

    def test_staff_user_can_access_teacher_signup_when_closed(self):
        staff = User.objects.create_user(
            username="ops_admin",
            email="ops@example.com",
            password="StrongPass123",
            role=User.Role.STUDENT,
            is_staff=True,
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("accounts:teacher_signup"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="signupForm"')

    @override_settings(
        TEACHER_SIGNUP_ENABLED=False,
        TEACHER_SIGNUP_INVITE_CODE="secret-invite-2026",
    )
    def test_invite_code_allows_signup_and_rejects_invalid_or_tampered_codes(self):
        wrong_get = self.client.get(
            reverse("accounts:teacher_signup"), {"invite": "wrong-code"}
        )
        self.assertEqual(wrong_get.status_code, 403)

        valid_get = self.client.get(
            reverse("accounts:teacher_signup"), {"invite": "secret-invite-2026"}
        )
        self.assertEqual(valid_get.status_code, 200)
        self.assertContains(
            valid_get,
            '<input type="hidden" name="invite_code" value="secret-invite-2026">',
        )

        tampered_post = self.client.post(
            reverse("accounts:teacher_signup"),
            {
                "username": "tampered_teacher",
                "email": "tampered@example.com",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "timezone": "UTC",
                "invite_code": "bad-code",
            },
        )
        self.assertEqual(tampered_post.status_code, 403)
        self.assertFalse(User.objects.filter(username="tampered_teacher").exists())

        valid_post = self.client.post(
            reverse("accounts:teacher_signup"),
            {
                "username": "invited_teacher",
                "email": "invited@example.com",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "timezone": "UTC",
                "invite_code": "secret-invite-2026",
            },
        )
        self.assertEqual(valid_post.status_code, 302)
        self.assertTrue(User.objects.filter(username="invited_teacher").exists())

    @override_settings(
        TEACHER_SIGNUP_ENABLED=True,
        TEACHER_SIGNUP_IP_LIMIT=2,
        TEACHER_SIGNUP_IP_WINDOW_SECONDS=3600,
    )
    def test_teacher_signup_post_is_rate_limited_with_retry_after(self):
        url = reverse("accounts:teacher_signup")
        bad_payload = {
            "username": "rate_teacher",
            "email": "not-an-email",
            "password1": "StrongPass123",
            "password2": "StrongPass123",
            "timezone": "UTC",
        }
        self.assertEqual(self.client.post(url, bad_payload).status_code, 200)
        self.assertEqual(self.client.post(url, bad_payload).status_code, 200)
        blocked = self.client.post(url, bad_payload)
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertContains(
            blocked,
            "Too many sign-up attempts from this IP address",
            status_code=429,
        )

        # Student signup bucket must remain independent of teacher signup attempts
        student_get = self.client.get(reverse("accounts:student_signup"))
        self.assertEqual(student_get.status_code, 200)

    @override_settings(
        TEACHER_SIGNUP_ENABLED=False,
        TEACHER_SIGNUP_INVITE_CODE="real-code",
        TEACHER_SIGNUP_IP_LIMIT=2,
        TEACHER_SIGNUP_IP_WINDOW_SECONDS=3600,
    )
    def test_invalid_invite_guesses_are_rate_limited_without_leaking_form(self):
        url = reverse("accounts:teacher_signup")
        self.assertEqual(self.client.get(url, {"invite": "guess-1"}).status_code, 403)
        self.assertEqual(self.client.get(url, {"invite": "guess-2"}).status_code, 403)
        blocked = self.client.get(url, {"invite": "guess-3"})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("Retry-After", blocked)
        self.assertNotContains(blocked, 'id="signupForm"', status_code=429)

    @override_settings(TEACHER_SIGNUP_ENABLED=True)
    def test_signup_creates_authenticated_teacher_with_exactly_one_profile(self):
        response = self.client.post(
            reverse("accounts:teacher_signup"),
            {
                "username": "new_teacher",
                "email": "newteacher@example.com",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "timezone": "UTC",
            },
        )

        self.assertEqual(response.status_code, 302)

        user = User.objects.get(username="new_teacher")
        self.assertEqual(user.role, User.Role.TEACHER)

        # regression test: a signal + a form-level create() once raced
        # and caused IntegrityError — confirm exactly one profile exists,
        # not zero and not two
        self.assertEqual(TeacherProfile.objects.filter(user=user).count(), 1)

        # confirm the user is actually logged in after signup
        response = self.client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(response.status_code, 200)

    @override_settings(TEACHER_SIGNUP_ENABLED=True)
    def test_signup_ignores_injected_role_field(self):
        # mirrors the equivalent student test — even if someone tries
        # to POST role=student through this teacher-signup form, the
        # view must force role=TEACHER regardless of form input
        response = self.client.post(
            reverse("accounts:teacher_signup"),
            {
                "username": "sneaky_teacher",
                "email": "sneaky@example.com",
                "password1": "StrongPass123",
                "password2": "StrongPass123",
                "timezone": "UTC",
                "role": "student",
            },
        )
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="sneaky_teacher")
        self.assertEqual(user.role, User.Role.TEACHER)


class PasswordResetTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="resetuser",
            email="resetuser@example.com",
            password="OldPassword123!",
            role=User.Role.STUDENT,
        )
        self.inactive_user = User.objects.create_user(
            username="inactiveuser",
            email="inactive@example.com",
            password="OldPassword123!",
            is_active=False,
            role=User.Role.STUDENT,
        )

    def test_login_page_has_forgot_password_link(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("accounts:password_reset"))
        self.assertContains(response, "Forgot password?")

    def test_password_reset_request_valid_email_sends_email_and_redirects(self):
        response = self.client.post(
            reverse("accounts:password_reset"),
            {
                "email": "resetuser@example.com",
            },
        )
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["resetuser@example.com"])
        self.assertIn("Password reset for English by Mary", email.subject)
        self.assertIn("24 hours", email.body)
        # Verify HTML alternative was also generated with the brand and link
        self.assertEqual(len(email.alternatives), 1)
        self.assertIn("24 hours", email.alternatives[0][0])
        # Check reset URL structure in the email body
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        self.assertIn(f"/accounts/reset/{uid}/", email.body)

    @override_settings(SITE_NAME="Custom Tutor Platform")
    def test_password_reset_email_uses_dynamic_site_name(self):
        self.client.post(
            reverse("accounts:password_reset"),
            {"email": "resetuser@example.com"},
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(
            "Password reset for Custom Tutor Platform", mail.outbox[0].subject
        )

    def test_password_reset_request_nonexistent_email_sends_no_email_and_redirects(
        self,
    ):
        response = self.client.post(
            reverse("accounts:password_reset"),
            {
                "email": "nonexistent@example.com",
            },
        )
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_password_reset_request_inactive_user_sends_no_email(self):
        response = self.client.post(
            reverse("accounts:password_reset"),
            {
                "email": "inactive@example.com",
            },
        )
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def _confirm_password_reset(self, user, new_password="NewValidPassword123!"):
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        reset_url = reverse(
            "accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token}
        )
        response = self.client.get(reset_url, follow=True)
        self.assertEqual(response.status_code, 200)
        post_url = response.redirect_chain[0][0]
        return self.client.post(
            post_url,
            {
                "new_password1": new_password,
                "new_password2": new_password,
            },
        )

    def test_password_reset_confirm_valid_token_changes_password(self):
        self.assertFalse(self.user.is_email_verified)
        post_response = self._confirm_password_reset(self.user, "NewValidPassword123!")
        self.assertRedirects(post_response, reverse("accounts:password_reset_complete"))

        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)
        self.assertFalse(self.user.check_password("OldPassword123!"))
        self.assertTrue(self.user.check_password("NewValidPassword123!"))

        login_response = self.client.post(
            reverse("accounts:login"),
            {
                "username": "resetuser",
                "password": "NewValidPassword123!",
            },
        )
        self.assertTrue(login_response.wsgi_request.user.is_authenticated)

    def test_password_reset_confirm_auto_verifies_unverified_user_and_invalidates_signup_token(
        self,
    ):
        self.assertFalse(self.user.is_email_verified)
        signup_token = email_verification_token_generator.make_token(self.user)
        user, status = email_verification_token_generator.check_token(signup_token)
        self.assertEqual(status, "valid")
        self.assertEqual(user, self.user)

        post_response = self._confirm_password_reset(self.user, "BrandNewPass123!")
        self.assertRedirects(post_response, reverse("accounts:password_reset_complete"))

        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)
        self.assertTrue(self.user.check_password("BrandNewPass123!"))

        invalid_user, invalid_status = email_verification_token_generator.check_token(
            signup_token
        )
        self.assertEqual(invalid_status, "invalid")
        self.assertIsNone(invalid_user)

        verify_url = reverse("accounts:verify_email", kwargs={"token": signup_token})
        verify_response = self.client.get(verify_url)
        self.assertEqual(verify_response.status_code, 400)
        self.assertTemplateUsed(verify_response, "accounts/verify_email_invalid.html")

    def test_password_reset_confirm_invalidates_outstanding_email_change_and_revocation_tokens(
        self,
    ):
        self.user.pending_email = "pending_new@example.com"
        self.user.save()

        change_token = email_change_token_generator.make_token(self.user)
        revocation_token = email_change_revocation_token_generator.make_token(self.user)

        user, status = email_change_token_generator.check_token(change_token)
        self.assertEqual(status, "valid")
        user, status = email_change_revocation_token_generator.check_token(
            revocation_token
        )
        self.assertEqual(status, "valid")

        self._confirm_password_reset(self.user, "BrandNewPass123!")

        user, status = email_change_token_generator.check_token(change_token)
        self.assertEqual(status, "invalid")
        self.assertIsNone(user)

        user, status = email_change_revocation_token_generator.check_token(
            revocation_token
        )
        self.assertEqual(status, "invalid")
        self.assertIsNone(user)

        confirm_url = reverse(
            "accounts:confirm_email_change", kwargs={"token": change_token}
        )
        confirm_response = self.client.get(confirm_url)
        self.assertEqual(confirm_response.status_code, 400)
        self.assertTemplateUsed(confirm_response, "accounts/verify_email_invalid.html")

        revoke_url = reverse(
            "accounts:revoke_email_change", kwargs={"token": revocation_token}
        )
        revoke_response = self.client.get(revoke_url)
        self.assertEqual(revoke_response.status_code, 400)
        self.assertTemplateUsed(
            revoke_response, "accounts/revoke_email_change_invalid.html"
        )

    def test_password_reset_confirm_preserves_verified_status_for_already_verified_user(
        self,
    ):
        self.user.is_email_verified = True
        self.user.save()

        self._confirm_password_reset(self.user, "BrandNewPass123!")

        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)
        self.assertTrue(self.user.check_password("BrandNewPass123!"))

    def test_teacher_password_reset_confirm_auto_verifies_email(self):
        teacher = User.objects.create_user(
            username="resetteacher",
            email="resetteacher@example.com",
            password="OldPassword123!",
            role=User.Role.TEACHER,
        )
        self.assertFalse(teacher.is_email_verified)

        self._confirm_password_reset(teacher, "BrandNewPass123!")

        teacher.refresh_from_db()
        self.assertTrue(teacher.is_email_verified)

    def test_password_reset_confirm_invalid_token_rejects(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        invalid_url = reverse(
            "accounts:password_reset_confirm",
            kwargs={"uidb64": uid, "token": "invalid-token-123"},
        )

        response = self.client.get(invalid_url)
        self.assertEqual(response.status_code, 200)
        # Should render invalid token message / not display password fields
        self.assertContains(response, "invalid")

        # Attempt to POST new password should not change password
        self.client.post(
            invalid_url,
            {
                "new_password1": "NewValidPassword123!",
                "new_password2": "NewValidPassword123!",
            },
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("OldPassword123!"))

    @override_settings(PASSWORD_RESET_TIMEOUT=-1)
    def test_password_reset_confirm_expired_token_rejects(self):
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        expired_url = reverse(
            "accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token}
        )

        response = self.client.get(expired_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "invalid")


class StudentUnifiedSettingsTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(
            username="settings_student",
            email="settings_student@example.com",
            password="OldPassword123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
            first_name="Jane",
            last_name="Doe",
            timezone="UTC",
        )
        self.teacher = User.objects.create_user(
            username="settings_teacher",
            email="settings_teacher@example.com",
            password="TeacherPassword123!",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)

    def test_student_settings_saves_first_last_name_timezone_and_remove_avatar(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.student)
        tiny_gif = (
            b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
            b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01"
            b"\x00\x00\x02\x02D\x01\x00;"
        )
        avatar = SimpleUploadedFile("avatar.gif", tiny_gif, content_type="image/gif")
        res = self.client.post(
            reverse("accounts:profile_settings"),
            {
                "first_name": "Alice",
                "last_name": "Smith",
                "timezone": "America/New_York",
                "profile_picture": avatar,
            },
        )
        self.assertRedirects(res, reverse("accounts:profile_settings"))
        self.student.refresh_from_db()
        self.assertEqual(self.student.first_name, "Alice")
        self.assertEqual(self.student.last_name, "Smith")
        self.assertEqual(self.student.timezone, "America/New_York")
        profile = self.student.student_profile
        self.assertTrue(bool(profile.profile_picture))

        # Remove Photo action
        res_remove = self.client.post(
            reverse("accounts:profile_settings"),
            {
                "first_name": "Alice",
                "last_name": "Smith",
                "timezone": "America/New_York",
                "remove_avatar": "1",
            },
        )
        self.assertRedirects(res_remove, reverse("accounts:profile_settings"))
        profile.refresh_from_db()
        self.assertFalse(bool(profile.profile_picture))

    def test_student_settings_renders_readonly_email_verified_and_change_email_trigger(
        self,
    ):
        self.client.force_login(self.student)
        res = self.client.get(reverse("accounts:profile_settings"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn("settings_student@example.com", html)
        self.assertIn("Verified", html)
        self.assertIn("Change email", html)
        self.assertIn('id="changeEmailModal"', html)
        self.assertIn('id="changePasswordForm"', html)
        self.assertIn('id="deactivateAccountModal"', html)
        self.assertIn('id="id_old_password"', html)
        self.assertNotIn("autofocus", html)

    def test_student_change_password_updates_password_and_rejects_wrong_current(self):
        self.client.force_login(self.student)
        bad_res = self.client.post(
            reverse("accounts:change_password"),
            {
                "old_password": "WrongPassword!",
                "new_password1": "BrandNewPass456!",
                "new_password2": "BrandNewPass456!",
            },
        )
        self.assertEqual(bad_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("OldPassword123!"))

        good_res = self.client.post(
            reverse("accounts:change_password"),
            {
                "old_password": "OldPassword123!",
                "new_password1": "BrandNewPass456!",
                "new_password2": "BrandNewPass456!",
            },
        )
        self.assertRedirects(good_res, reverse("accounts:profile_settings"))
        self.student.refresh_from_db()
        self.assertTrue(self.student.check_password("BrandNewPass456!"))
        # Session preserved after update_session_auth_hash
        self.assertIn("_auth_user_id", self.client.session)

    def test_student_settings_displays_deactivation_blockers_upfront(self):
        from wallet.services import credit_wallet, get_or_create_wallet

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("15.00"),
            idempotency_key="deact-blocker-seed-1",
            reference_id="seed-1",
            description="Seed",
        )
        self.client.force_login(self.student)
        res = self.client.get(reverse("accounts:profile_settings"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertIn("Your wallet still has $15.00 available", html)
        self.assertIn(reverse("wallet:student_wallet"), html)
        self.assertNotIn(f"wallet #{wallet.id}", html)
        self.assertNotIn("settled balance", html.lower())
        self.assertEqual(html.count("Your wallet still has $15.00 available"), 1)

    def test_deactivate_account_requires_password_and_anonymizes_when_eligible(self):
        self.client.force_login(self.student)

        # Wrong password -> stays active and shows error
        bad_res = self.client.post(
            reverse("accounts:deactivate_account"),
            {"current_password": "WrongPassword!"},
        )
        self.assertEqual(bad_res.status_code, 200)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)

        # Correct password -> anonymizes and logs out
        good_res = self.client.post(
            reverse("accounts:deactivate_account"),
            {"current_password": "OldPassword123!"},
        )
        self.assertEqual(good_res.status_code, 302)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertEqual(self.student.first_name, "Anonymized")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_deactivate_account_blocks_when_ineligible(self):
        from wallet.services import credit_wallet, get_or_create_wallet

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("10.00"),
            idempotency_key="deact-block-2",
            reference_id="seed-2",
            description="Seed",
        )
        self.client.force_login(self.student)
        res = self.client.post(
            reverse("accounts:deactivate_account"),
            {"current_password": "OldPassword123!"},
        )
        self.assertEqual(res.status_code, 200)
        self.student.refresh_from_db()
        self.assertTrue(self.student.is_active)
        html = res.content.decode()
        self.assertIn("Your wallet still has $10.00 available", html)
        self.assertIn(reverse("wallet:student_wallet"), html)
        self.assertNotIn(f"wallet #{wallet.id}", html)
        self.assertNotIn("settled balance", html.lower())
        # Both the Danger Zone card and the auto-opened modal alert show the friendly blocker
        modal_html = html.split('id="deactivateAccountModal"', 1)[1]
        self.assertIn("Your wallet still has $10.00 available", modal_html)
        self.assertIn(reverse("wallet:student_wallet"), modal_html)

    def test_student_deactivation_blockers_deduplicate_package_and_cover_reserved_and_bookings(
        self,
    ):
        from datetime import timedelta

        from django.utils import timezone

        from accounts.services import (
            get_deactivation_blockers,
            get_student_deactivation_blockers,
        )
        from booking.models import Booking
        from packages.models import PackageOffer, StudentPackage
        from wallet.services import credit_wallet, get_or_create_wallet, reserve_funds

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("25.00"),
            idempotency_key="deact-dedup-1",
            reference_id="dedup-1",
            description="Seed",
        )
        reserve_funds(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("25.00"),
            idempotency_key="deact-dedup-res-1",
            reference_id="dedup-res-1",
            description="Reserve",
        )
        wallet.package_balance = Decimal("50.00")
        wallet.settled_balance = Decimal("75.00")
        wallet.save(update_fields=["package_balance", "settled_balance"])

        offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher.teacher_profile,
            title="Starter 3",
            lesson_count=3,
            duration_minutes=25,
            discount_percent=Decimal("10.00"),
            is_active=True,
        )
        StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher.teacher_profile,
            source_offer=offer,
            title=offer.title,
            total_credits=3,
            duration_minutes=25,
            total_paid=Decimal("50.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
            status=StudentPackage.Status.ACTIVE,
        )
        start = timezone.now() + timedelta(days=2)
        Booking.objects.create(
            student=self.student,
            teacher=self.teacher.teacher_profile,
            start_at=start,
            end_at=start + timedelta(minutes=25),
            duration_minutes=25,
            status=Booking.Status.PENDING,
            lesson_type=Booking.LessonType.REGULAR,
            price=Decimal("20.00"),
        )

        raw = get_deactivation_blockers(self.student)
        self.assertTrue(any(f"wallet #{wallet.id}" in msg for msg in raw))

        friendly = get_student_deactivation_blockers(self.student)
        codes = [b["code"] for b in friendly]
        self.assertEqual(
            codes, ["wallet_reserved", "active_packages", "pending_bookings"]
        )
        self.assertTrue(all("wallet #" not in b["message"] for b in friendly))
        self.assertIn("$25.00 reserved", friendly[0]["message"])
