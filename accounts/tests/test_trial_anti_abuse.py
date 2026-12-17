import hashlib
import hmac
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.forms import StudentSignUpForm
from accounts.rate_limiting import (
    SIGNUP_IP_LIMIT,
    TRIAL_BOOKING_IP_LIMIT,
    check_signup_rate_limit,
    check_trial_booking_rate_limit,
    record_signup_attempt,
    record_trial_booking_attempt,
)
from accounts.utils import (
    canonicalize_email,
    compute_canonical_email_hash,
    is_disposable_email_domain,
)

User = get_user_model()


class CanonicalEmailHashTests(SimpleTestCase):
    def test_canonicalize_email_normalizes_gmail_dots_plus_tags_and_googlemail(self):
        self.assertEqual(
            canonicalize_email("  Alice.B.Smith+FreeTrial@Gmail.COM  "),
            "alicebsmith@gmail.com",
        )
        self.assertEqual(
            canonicalize_email("a.l.i.c.e+tag1@googlemail.com"),
            "alice@gmail.com",
        )

    def test_canonicalize_email_strips_plus_tags_on_major_providers_preserving_dots(
        self,
    ):
        for domain in (
            "outlook.com",
            "hotmail.com",
            "live.com",
            "icloud.com",
            "proton.me",
            "protonmail.com",
            "yahoo.com",
        ):
            self.assertEqual(
                canonicalize_email(f"First.Last+trial2@{domain.upper()}"),
                f"first.last@{domain}",
            )

    def test_canonicalize_email_preserves_custom_domain_local_part_and_handles_invalid(
        self,
    ):
        self.assertEqual(
            canonicalize_email("First.Last+dept@Example.ORG"),
            "first.last+dept@example.org",
        )
        self.assertEqual(canonicalize_email(""), "")
        self.assertEqual(canonicalize_email(None), "")
        self.assertEqual(canonicalize_email("not-an-email"), "")

    @override_settings(
        TRIAL_CLAIM_HMAC_KEY="configured-test-hmac-key",
        SECRET_KEY="secret-a",
    )
    def test_compute_canonical_email_hash_uses_configured_hmac_key(self):
        expected = hmac.new(
            b"configured-test-hmac-key",
            b"alice@gmail.com",
            hashlib.sha256,
        ).hexdigest()

        digest_1 = compute_canonical_email_hash("A.L.I.C.E+tag@googlemail.com")
        self.assertEqual(digest_1, expected)
        self.assertEqual(len(digest_1), 64)

        with override_settings(SECRET_KEY="secret-b"):
            digest_2 = compute_canonical_email_hash("alice@gmail.com")
        self.assertEqual(digest_2, expected)

    @override_settings(TRIAL_CLAIM_HMAC_KEY="", SECRET_KEY="stable-fallback-secret")
    def test_compute_canonical_email_hash_falls_back_deterministically_when_unset(self):
        digest_a = compute_canonical_email_hash("Bob.Smith+1@gmail.com")
        digest_b = compute_canonical_email_hash("bobsmith@googlemail.com")
        digest_other = compute_canonical_email_hash("carol@gmail.com")

        self.assertEqual(len(digest_a), 64)
        self.assertEqual(digest_a, digest_b)
        self.assertNotEqual(digest_a, digest_other)
        self.assertEqual(digest_a, digest_a.lower())
        self.assertEqual(compute_canonical_email_hash(""), "")


class DisposableEmailBlockingTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_is_disposable_email_domain_detects_known_and_subdomain_providers(self):
        for bad_email in (
            "burner@mailinator.com",
            "USER@YOPMAIL.COM",
            "test@sub.guerrillamail.com",
            "temp@10minutemail.com",
            "abc@tempmail.com",
            "def@trashmail.com",
            "ghi@getnada.com",
            "jkl@maildrop.cc",
        ):
            self.assertTrue(
                is_disposable_email_domain(bad_email),
                f"Expected {bad_email} to be flagged as disposable",
            )

        for ok_email in (
            "student@gmail.com",
            "student@outlook.com",
            "student@icloud.com",
            "student@proton.me",
            "student@example.com",
        ):
            self.assertFalse(
                is_disposable_email_domain(ok_email),
                f"Expected {ok_email} to be allowed",
            )

    def test_student_signup_form_and_view_reject_disposable_emails(self):
        form = StudentSignUpForm(
            data={
                "first_name": "Throwaway",
                "email": "Throwaway@Mailinator.com",
                "password1": "ComplexPass123!",
                "timezone": "UTC",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

        response = self.client.post(
            reverse("accounts:student_signup"),
            {
                "first_name": "Throwaway",
                "email": "someone@yopmail.com",
                "password1": "ComplexPass123!",
                "timezone": "UTC",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Disposable or temporary email")
        self.assertFalse(User.objects.filter(email="someone@yopmail.com").exists())


class SignupAndTrialRateLimitingTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_signup_ip_sliding_window_rate_limit_unit(self):
        ip = "203.0.113.10"
        with patch("time.time", return_value=1000.0):
            for _ in range(SIGNUP_IP_LIMIT):
                allowed, _ = check_signup_rate_limit(ip)
                self.assertTrue(allowed)
                record_signup_attempt(ip)

            is_allowed, retry_after = check_signup_rate_limit(ip)
            self.assertFalse(is_allowed)
            self.assertEqual(retry_after, 3600)

        # After sliding window passes, attempts are allowed again
        with patch("time.time", return_value=4601.0):
            allowed, retry_after = check_signup_rate_limit(ip)
            self.assertTrue(allowed)
            self.assertEqual(retry_after, 0)

    def test_trial_booking_ip_sliding_window_rate_limit_unit(self):
        ip = "203.0.113.20"
        with patch("time.time", return_value=2000.0):
            for _ in range(TRIAL_BOOKING_IP_LIMIT):
                allowed, _ = check_trial_booking_rate_limit(ip)
                self.assertTrue(allowed)
                record_trial_booking_attempt(ip)

            is_allowed, retry_after = check_trial_booking_rate_limit(ip)
            self.assertFalse(is_allowed)
            self.assertEqual(retry_after, 3600)

        # Isolated by IP
        self.assertTrue(check_trial_booking_rate_limit("203.0.113.21")[0])

    def test_student_signup_view_returns_429_when_ip_burst_exceeded(self):
        url = reverse("accounts:student_signup")
        for idx in range(SIGNUP_IP_LIMIT):
            resp = self.client.post(
                url,
                {
                    "first_name": f"Learner{idx}",
                    "email": f"burst_{idx}@example.com",
                    "password1": "ComplexPass123!",
                    "timezone": "UTC",
                },
                REMOTE_ADDR="198.51.100.5",
            )
            self.assertEqual(resp.status_code, 302)
            self.client.logout()

        throttled = self.client.post(
            url,
            {
                "first_name": "Blocked",
                "email": "burst_blocked@example.com",
                "password1": "ComplexPass123!",
                "timezone": "UTC",
            },
            REMOTE_ADDR="198.51.100.5",
        )
        self.assertEqual(throttled.status_code, 429)
        self.assertIn("Retry-After", throttled.headers)
        self.assertContains(throttled, "Too many sign-up attempts", status_code=429)
        self.assertFalse(
            User.objects.filter(email="burst_blocked@example.com").exists()
        )

        # Different IP still succeeds
        other_ip = self.client.post(
            url,
            {
                "first_name": "Allowed",
                "email": "burst_other_ip@example.com",
                "password1": "ComplexPass123!",
                "timezone": "UTC",
            },
            REMOTE_ADDR="198.51.100.6",
        )
        self.assertEqual(other_ip.status_code, 302)
