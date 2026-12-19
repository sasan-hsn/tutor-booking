import base64
import hashlib
import time
from io import StringIO
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from google.auth.exceptions import GoogleAuthError

from accounts.models import SocialAccount, StudentProfile, User
from accounts.oauth import (
    GOOGLE_HTTP_TIMEOUT_SECONDS,
    MAX_PENDING_OAUTH_STATES,
    OAUTH_SESSION_KEY,
    OAUTH_STATE_TTL_SECONDS,
    GoogleOAuthError,
    _TimeoutSession,
    build_google_authorization_url,
    build_google_redirect_uri,
    exchange_code_for_tokens,
    generate_pkce_pair,
    is_google_oauth_enabled,
    pop_pending_oauth_state,
    store_pending_oauth_state,
    verify_google_id_token,
)
from portfolio.models import FunnelEvent, TeacherProfile

GOOGLE_ENABLED_SETTINGS = {
    "GOOGLE_OAUTH_ENABLED": True,
    "GOOGLE_OAUTH_CLIENT_ID": "test-google-client-id.apps.googleusercontent.com",
    "GOOGLE_OAUTH_CLIENT_SECRET": "test-google-client-secret",
    "SITE_URL": "https://englishwithmary.ir",
}


def _make_claims(
    *,
    sub="google-sub-12345",
    email="alice@gmail.com",
    email_verified=True,
    nonce="expected-nonce",
    aud="test-google-client-id.apps.googleusercontent.com",
    iss="https://accounts.google.com",
    given_name="Alice",
    family_name="Smith",
    name="Alice Smith",
):
    return {
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "nonce": nonce,
        "aud": aud,
        "iss": iss,
        "given_name": given_name,
        "family_name": family_name,
        "name": name,
    }


class GoogleOAuthHelperTests(TestCase):
    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def test_is_google_oauth_enabled_respects_kill_switch_and_credentials(self):
        with override_settings(
            GOOGLE_OAUTH_ENABLED=False,
            GOOGLE_OAUTH_CLIENT_ID="",
            GOOGLE_OAUTH_CLIENT_SECRET="",
        ):
            self.assertFalse(is_google_oauth_enabled())

        with override_settings(
            GOOGLE_OAUTH_ENABLED=True,
            GOOGLE_OAUTH_CLIENT_ID="cid",
            GOOGLE_OAUTH_CLIENT_SECRET="",
        ):
            self.assertFalse(is_google_oauth_enabled())

        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            self.assertTrue(is_google_oauth_enabled())

        with override_settings(
            **{**GOOGLE_ENABLED_SETTINGS, "GOOGLE_OAUTH_ENABLED": False}
        ):
            self.assertFalse(is_google_oauth_enabled())

    def test_build_google_redirect_uri_ignores_spoofed_host_headers(self):
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            uri = build_google_redirect_uri()
            self.assertEqual(
                uri, "https://englishwithmary.ir/accounts/google/callback/"
            )

    def test_pkce_pair_matches_s256_specification(self):
        verifier, challenge = generate_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(challenge, expected)

    def test_authorization_url_uses_minimal_scopes_and_pkce(self):
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            url = build_google_authorization_url(
                state="st-1",
                nonce="nc-1",
                code_challenge="ch-1",
                redirect_uri="https://englishwithmary.ir/accounts/google/callback/",
            )
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "accounts.google.com")
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(query["scope"], ["openid email profile"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["prompt"], ["select_account"])
        self.assertEqual(query["state"], ["st-1"])
        self.assertEqual(query["nonce"], ["nc-1"])
        self.assertNotIn("login_hint", query)

    def test_pending_state_bounded_ttl_and_session_modified(self):
        class DummySession(dict):
            def __init__(self):
                super().__init__()
                self.modified = False

        session = DummySession()
        base_ts = time.time()

        # Store more than MAX_PENDING_OAUTH_STATES; oldest should be evicted.
        for idx in range(MAX_PENDING_OAUTH_STATES + 2):
            session.modified = False
            store_pending_oauth_state(
                session,
                state=f"state-{idx}",
                nonce=f"nonce-{idx}",
                code_verifier=f"verifier-{idx}",
                intent="auth",
                source="login",
                next_url="",
                timezone_name="UTC",
                now=base_ts + idx,
            )
            self.assertTrue(session.modified)

        self.assertEqual(len(session[OAUTH_SESSION_KEY]), MAX_PENDING_OAUTH_STATES)
        self.assertNotIn("state-0", session[OAUTH_SESSION_KEY])
        self.assertNotIn("state-1", session[OAUTH_SESSION_KEY])
        self.assertIn("state-6", session[OAUTH_SESSION_KEY])

        # Popping valid state succeeds once and marks session modified.
        session.modified = False
        popped = pop_pending_oauth_state(session, "state-6", now=base_ts + 10)
        self.assertIsNotNone(popped)
        self.assertEqual(popped["nonce"], "nonce-6")
        self.assertTrue(session.modified)

        # Replay fails.
        self.assertIsNone(pop_pending_oauth_state(session, "state-6", now=base_ts + 10))

        # Expired state is pruned and persists modification.
        session.modified = False
        expired = pop_pending_oauth_state(
            session,
            "state-2",
            now=base_ts + OAUTH_STATE_TTL_SECONDS + 10,
        )
        self.assertIsNone(expired)
        self.assertTrue(session.modified)
        self.assertNotIn(OAUTH_SESSION_KEY, session)

    @patch("accounts.oauth.requests.post")
    def test_exchange_code_for_tokens_enforces_timeout_and_errors(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"id_token": "raw.jwt.token"}
        mock_post.return_value = mock_response

        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            data = exchange_code_for_tokens(
                code="auth-code",
                code_verifier="pkce-verifier",
                redirect_uri="https://englishwithmary.ir/accounts/google/callback/",
            )
        self.assertEqual(data["id_token"], "raw.jwt.token")
        _, kwargs = mock_post.call_args
        self.assertEqual(kwargs["timeout"], GOOGLE_HTTP_TIMEOUT_SECONDS)

        mock_post.side_effect = requests.Timeout("timed out")
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            with self.assertRaises(GoogleOAuthError) as ctx:
                exchange_code_for_tokens(
                    code="auth-code",
                    code_verifier="pkce-verifier",
                    redirect_uri="https://englishwithmary.ir/accounts/google/callback/",
                )
        self.assertEqual(ctx.exception.code, "token_exchange_failed")

        mock_post.side_effect = None
        bad_resp = MagicMock()
        bad_resp.status_code = 400
        mock_post.return_value = bad_resp
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            with self.assertRaises(GoogleOAuthError) as ctx:
                exchange_code_for_tokens(
                    code="auth-code",
                    code_verifier="pkce-verifier",
                    redirect_uri="https://englishwithmary.ir/accounts/google/callback/",
                )
        self.assertEqual(ctx.exception.code, "token_exchange_rejected")

        no_token_resp = MagicMock()
        no_token_resp.status_code = 200
        no_token_resp.json.return_value = {"access_token": "abc"}
        mock_post.return_value = no_token_resp
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            with self.assertRaises(GoogleOAuthError) as ctx:
                exchange_code_for_tokens(
                    code="auth-code",
                    code_verifier="pkce-verifier",
                    redirect_uri="https://englishwithmary.ir/accounts/google/callback/",
                )
        self.assertEqual(ctx.exception.code, "missing_id_token")

    def test_timeout_session_applies_default_timeout(self):
        sess = _TimeoutSession(timeout=GOOGLE_HTTP_TIMEOUT_SECONDS)
        with patch.object(requests.Session, "request", return_value="ok") as mock_req:
            result = sess.request("GET", "https://www.googleapis.com/oauth2/v3/certs")
        self.assertEqual(result, "ok")
        _, kwargs = mock_req.call_args
        self.assertEqual(kwargs["timeout"], GOOGLE_HTTP_TIMEOUT_SECONDS)
        sess.close()

    @patch("accounts.oauth.id_token.verify_oauth2_token")
    def test_verify_google_id_token_checks_claims_and_errors(self, mock_verify):
        mock_verify.return_value = _make_claims(iss="accounts.google.com")
        with override_settings(**GOOGLE_ENABLED_SETTINGS):
            claims = verify_google_id_token("raw-jwt", expected_nonce="expected-nonce")
        self.assertEqual(claims["sub"], "google-sub-12345")
        self.assertEqual(claims["email"], "alice@gmail.com")
        _, verify_kwargs = mock_verify.call_args
        self.assertEqual(verify_kwargs["clock_skew_in_seconds"], 10)
        self.assertEqual(
            verify_kwargs["audience"],
            GOOGLE_ENABLED_SETTINGS["GOOGLE_OAUTH_CLIENT_ID"],
        )

        # Ensure invalid claims are rejected strictly.
        invalid_cases = [
            (_make_claims(iss="https://evil.example"), "invalid_issuer"),
            (_make_claims(aud="other-client-id"), "invalid_audience"),
            (_make_claims(sub="   "), "missing_subject"),
            (_make_claims(nonce="wrong-nonce"), "invalid_nonce"),
            (_make_claims(email_verified=False), "email_unverified"),
            (_make_claims(email_verified="true"), "email_unverified"),
            (_make_claims(email=""), "missing_email"),
        ]
        for bad_claims, expected_code in invalid_cases:
            mock_verify.return_value = bad_claims
            with override_settings(**GOOGLE_ENABLED_SETTINGS):
                with self.assertRaises(GoogleOAuthError) as ctx:
                    verify_google_id_token("raw-jwt", expected_nonce="expected-nonce")
            self.assertEqual(ctx.exception.code, expected_code)

        for exc in (GoogleAuthError("bad sig"), requests.ConnectionError("boom")):
            mock_verify.side_effect = exc
            with override_settings(**GOOGLE_ENABLED_SETTINGS):
                with self.assertRaises(GoogleOAuthError) as ctx:
                    verify_google_id_token("raw-jwt", expected_nonce="expected-nonce")
            self.assertEqual(ctx.exception.code, "invalid_id_token")


@override_settings(**GOOGLE_ENABLED_SETTINGS)
class GoogleOAuthFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="mary_teacher",
            email="mary@example.com",
            password="TeacherPassword123!",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        TeacherProfile.objects.get_or_create(user=cls.teacher_user)

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _start_oauth(self, *, source="student_signup", next_url="", tz="Asia/Saigon"):
        resp = self.client.post(
            reverse("accounts:google_oauth_start"),
            {
                "intent": "auth",
                "source": source,
                "next": next_url,
                "timezone": tz,
            },
        )
        self.assertEqual(resp.status_code, 302)
        parsed = urlparse(resp["Location"])
        self.assertEqual(parsed.netloc, "accounts.google.com")
        query = parse_qs(parsed.query)
        return query["state"][0], query["nonce"][0]

    def test_kill_switch_hides_button_and_blocks_endpoints(self):
        with override_settings(GOOGLE_OAUTH_ENABLED=False):
            login_resp = self.client.get(reverse("accounts:login"))
            signup_resp = self.client.get(reverse("accounts:student_signup"))
            self.assertNotContains(login_resp, "Continue with Google")
            self.assertNotContains(signup_resp, "Continue with Google")

            start_resp = self.client.post(
                reverse("accounts:google_oauth_start"),
                {"intent": "auth", "source": "login", "next": "/dashboard/student/"},
                follow=True,
            )
            self.assertRedirects(
                start_resp,
                f"{reverse('accounts:login')}?next=%2Fdashboard%2Fstudent%2F",
            )
            self.assertContains(start_resp, "currently unavailable")

            cb_resp = self.client.get(
                reverse("accounts:google_oauth_callback"),
                {"state": "abc", "code": "123"},
                follow=True,
            )
            self.assertRedirects(cb_resp, reverse("accounts:login"))
            self.assertContains(cb_resp, "currently unavailable")

    def test_button_rendered_on_login_and_signup_only_preserving_next(self):
        login_resp = self.client.get(
            reverse("accounts:login"),
            {"next": "/dashboard/student/booking/?lesson_option=trial"},
        )
        signup_resp = self.client.get(
            reverse("accounts:student_signup"),
            {"next": "/?buy_single=trial"},
        )
        teacher_resp = self.client.get(reverse("accounts:teacher_signup"))

        self.assertContains(login_resp, "Continue with Google")
        self.assertContains(login_resp, "google-g.svg")
        self.assertContains(login_resp, "google_oauth.js")
        self.assertContains(
            login_resp,
            'value="/dashboard/student/booking/?lesson_option=trial"',
        )
        self.assertContains(login_resp, "timezone-aliases-data")

        self.assertContains(signup_resp, "Continue with Google")
        self.assertContains(signup_resp, "google_oauth.js")
        self.assertContains(signup_resp, 'value="/?buy_single=trial"')

        self.assertNotContains(teacher_resp, "Continue with Google")

    @override_settings(
        ALLOWED_HOSTS=["testserver", "www.englishwithmary.ir", "englishwithmary.ir"]
    )
    def test_start_ignores_spoofed_host_header_for_redirect_uri(self):
        resp = self.client.post(
            reverse("accounts:google_oauth_start"),
            {"intent": "auth", "source": "login"},
            HTTP_HOST="www.englishwithmary.ir",
            HTTP_X_FORWARDED_HOST="evil.example",
        )
        self.assertEqual(resp.status_code, 302)
        query = parse_qs(urlparse(resp["Location"]).query)
        self.assertEqual(
            query["redirect_uri"],
            ["https://englishwithmary.ir/accounts/google/callback/"],
        )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_new_student_google_signup_full_flow(self, mock_exchange, mock_verify):
        deep_next = "/dashboard/student/booking/?lesson_option=trial"
        state, nonce = self._start_oauth(
            source="student_signup",
            next_url=deep_next,
            tz="Asia/Saigon",
        )
        mock_exchange.return_value = {"id_token": "jwt-1"}
        mock_verify.return_value = _make_claims(
            sub="sub-new-student",
            email="New.Learner@Gmail.com",
            nonce=nonce,
            given_name="",
            family_name="Nguyen " + ("x" * 160),
            name="Minh Nguyen",
        )

        cb_resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-123"},
        )
        self.assertEqual(cb_resp.status_code, 302)
        self.assertEqual(cb_resp["Location"], deep_next)
        self.assertIn("visitor_id", cb_resp.cookies)

        user = User.objects.get(email="new.learner@gmail.com")
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertTrue(user.is_email_verified)
        self.assertEqual(user.timezone, "Asia/Ho_Chi_Minh")
        self.assertEqual(user.first_name, "Minh")
        self.assertEqual(len(user.last_name), 150)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.password.startswith("!"))
        self.assertTrue(StudentProfile.objects.filter(user=user).exists())
        self.assertEqual(len(mail.outbox), 0)

        social = SocialAccount.objects.get(user=user)
        self.assertEqual(social.provider, SocialAccount.Provider.GOOGLE)
        self.assertEqual(social.provider_subject, "sub-new-student")
        self.assertEqual(social.email_at_link, "new.learner@gmail.com")
        self.assertIsNotNone(social.last_login_at)

        events = {
            e.event_name: e.metadata for e in FunnelEvent.objects.filter(user=user)
        }
        self.assertEqual(
            events[FunnelEvent.EventName.SIGNUP_COMPLETED]["provider"], "google"
        )
        self.assertTrue(events[FunnelEvent.EventName.SIGNUP_COMPLETED]["has_next"])
        self.assertEqual(
            events[FunnelEvent.EventName.EMAIL_VERIFIED]["provider"], "google"
        )

        # Verify database integrity check accepts Google-only unusable password hash.
        out = StringIO()
        call_command(
            "verify_database_integrity",
            "--no-check-media",
            stdout=out,
        )
        self.assertIn("PASSED", out.getvalue())

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_new_student_name_falls_back_to_email_local_part(
        self, mock_exchange, mock_verify
    ):
        state, nonce = self._start_oauth(source="login", tz="Invalid/Zone")
        mock_exchange.return_value = {"id_token": "jwt-2"}
        mock_verify.return_value = _make_claims(
            sub="sub-fallback",
            email="learner_42@gmail.com",
            nonce=nonce,
            given_name="",
            family_name="",
            name="",
        )

        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-2"},
        )
        self.assertRedirects(resp, reverse("booking:student_dashboard"))
        user = User.objects.get(email="learner_42@gmail.com")
        self.assertEqual(user.first_name, "learner_42")
        self.assertEqual(user.timezone, "UTC")

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_returning_student_login_by_sub_preserves_profile_and_works_after_email_change(
        self, mock_exchange, mock_verify
    ):
        user = User.objects.create_user(
            username="existing_google_student",
            email="updated@outlook.com",
            role=User.Role.STUDENT,
            first_name="CustomName",
            last_name="CustomLast",
            timezone="Asia/Tokyo",
            is_email_verified=True,
        )
        user.set_unusable_password()
        user.save(update_fields=["password"])
        social = SocialAccount.objects.create(
            user=user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-returning-1",
            email_at_link="original@gmail.com",
        )

        state, nonce = self._start_oauth(source="login", tz="Europe/London")
        mock_exchange.return_value = {"id_token": "jwt-return"}
        mock_verify.return_value = _make_claims(
            sub="sub-returning-1",
            email="original@gmail.com",
            nonce=nonce,
            given_name="DifferentGoogleName",
            family_name="DifferentLast",
        )

        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-return"},
        )
        self.assertRedirects(resp, reverse("booking:student_dashboard"))
        self.assertEqual(resp.wsgi_request.user.pk, user.pk)

        user.refresh_from_db()
        social.refresh_from_db()
        self.assertEqual(user.first_name, "CustomName")
        self.assertEqual(user.last_name, "CustomLast")
        self.assertEqual(user.timezone, "Asia/Tokyo")
        self.assertEqual(user.email, "updated@outlook.com")
        self.assertIsNotNone(social.last_login_at)

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_existing_email_and_pending_email_fail_closed_in_ticket_1(
        self, mock_exchange, mock_verify
    ):
        User.objects.create_user(
            username="pw_student",
            email="pwstudent@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="reserved@gmail.com",
            is_email_verified=True,
        )

        for target_email, sub in (
            ("pwstudent@gmail.com", "sub-collide-active"),
            ("reserved@gmail.com", "sub-collide-pending"),
        ):
            state, nonce = self._start_oauth(source="login")
            mock_exchange.return_value = {"id_token": "jwt-collide"}
            mock_verify.return_value = _make_claims(
                sub=sub,
                email=target_email,
                nonce=nonce,
            )
            resp = self.client.get(
                reverse("accounts:google_oauth_callback"),
                {"state": state, "code": "code-collide"},
                follow=True,
            )
            self.assertRedirects(resp, reverse("accounts:login"))
            self.assertContains(resp, "already exists")
            self.assertFalse(
                SocialAccount.objects.filter(provider_subject=sub).exists()
            )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_disposable_email_rejected(self, mock_exchange, mock_verify):
        state, nonce = self._start_oauth(source="student_signup")
        mock_exchange.return_value = {"id_token": "jwt-disp"}
        mock_verify.return_value = _make_claims(
            sub="sub-disp",
            email="spammer@mailinator.com",
            nonce=nonce,
        )
        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-disp"},
            follow=True,
        )
        self.assertRedirects(resp, reverse("accounts:student_signup"))
        self.assertContains(resp, "Disposable")
        self.assertFalse(User.objects.filter(email="spammer@mailinator.com").exists())

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_returning_inactive_and_non_student_social_accounts_rejected(
        self, mock_exchange, mock_verify
    ):
        inactive_user = User.objects.create_user(
            username="inactive_google",
            email="inactive@gmail.com",
            role=User.Role.STUDENT,
            is_active=False,
        )
        SocialAccount.objects.create(
            user=inactive_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-inactive",
        )
        SocialAccount.objects.create(
            user=self.teacher_user,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-teacher",
        )

        state1, nonce1 = self._start_oauth(source="login")
        mock_exchange.return_value = {"id_token": "jwt-1"}
        mock_verify.return_value = _make_claims(
            sub="sub-inactive", email="inactive@gmail.com", nonce=nonce1
        )
        resp1 = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state1, "code": "code-1"},
            follow=True,
        )
        self.assertRedirects(resp1, reverse("accounts:login"))
        self.assertContains(resp1, "This account is inactive.")

        state2, nonce2 = self._start_oauth(source="login")
        mock_verify.return_value = _make_claims(
            sub="sub-teacher", email="mary@example.com", nonce=nonce2
        )
        resp2 = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state2, "code": "code-2"},
            follow=True,
        )
        self.assertRedirects(resp2, reverse("accounts:login"))
        self.assertContains(resp2, "Please sign in with your password.")

    def test_consent_cancel_and_oauth_error_return_to_origin_with_next(self):
        next_target = "/?buy_single=trial"
        state, _ = self._start_oauth(source="student_signup", next_url=next_target)
        cancel_resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "error": "access_denied"},
            follow=True,
        )
        self.assertRedirects(
            cancel_resp,
            f"{reverse('accounts:student_signup')}?next=%2F%3Fbuy_single%3Dtrial",
        )
        self.assertContains(cancel_resp, "Google sign-in was cancelled.")

        # Replaying the consumed state fails cleanly.
        replay_resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "replay"},
            follow=True,
        )
        self.assertRedirects(replay_resp, reverse("accounts:login"))
        self.assertContains(replay_resp, "expired or was invalid")

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_multi_tab_states_both_work_independently(self, mock_exchange, mock_verify):
        state_tab1, nonce_tab1 = self._start_oauth(source="login")
        _state_tab2, _nonce_tab2 = self._start_oauth(source="student_signup")
        mock_exchange.return_value = {"id_token": "jwt-tab1"}
        mock_verify.return_value = _make_claims(
            sub="sub-tab1", email="tab1@gmail.com", nonce=nonce_tab1
        )
        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state_tab1, "code": "code-tab1"},
        )
        self.assertRedirects(resp, reverse("booking:student_dashboard"))
        self.assertTrue(User.objects.filter(email="tab1@gmail.com").exists())

    def test_already_authenticated_user_redirects_without_mutating_session(self):
        student = User.objects.create_user(
            username="already_in",
            email="alreadyin@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.client.force_login(student)
        resp = self.client.post(
            reverse("accounts:google_oauth_start"),
            {"intent": "auth", "source": "login", "next": "/packages/my/"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/packages/my/")
        self.assertNotIn(OAUTH_SESSION_KEY, self.client.session)

    @patch("accounts.views.exchange_code_for_tokens")
    def test_token_exchange_error_redirects_gracefully_with_next(self, mock_exchange):
        state, _ = self._start_oauth(source="login", next_url="/packages/my/")
        mock_exchange.side_effect = GoogleOAuthError(
            "token_exchange_failed",
            "Could not reach Google to finish signing in. Please try again.",
        )
        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-err"},
            follow=True,
        )
        self.assertRedirects(
            resp, f"{reverse('accounts:login')}?next=%2Fpackages%2Fmy%2F"
        )
        self.assertContains(resp, "Could not reach Google")

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    @patch("accounts.views.SocialAccount.objects.create")
    def test_integrity_error_race_recovers_cleanly_and_rolls_back(
        self, mock_create, mock_exchange, mock_verify
    ):
        state, nonce = self._start_oauth(source="student_signup")
        mock_exchange.return_value = {"id_token": "jwt-race"}
        mock_verify.return_value = _make_claims(
            sub="sub-race", email="racer@gmail.com", nonce=nonce
        )
        mock_create.side_effect = IntegrityError("duplicate key")

        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-race"},
            follow=True,
        )
        self.assertRedirects(resp, reverse("accounts:student_signup"))
        self.assertContains(resp, "another request ran at the same time")
        self.assertFalse(User.objects.filter(email="racer@gmail.com").exists())

    @override_settings(GOOGLE_OAUTH_IP_LIMIT=1, GOOGLE_OAUTH_IP_WINDOW_SECONDS=900)
    def test_rate_limit_redirects_cleanly_with_retry_after(self):
        first = self.client.post(
            reverse("accounts:google_oauth_start"),
            {"intent": "auth", "source": "login"},
        )
        self.assertEqual(first.status_code, 302)
        self.assertEqual(urlparse(first["Location"]).netloc, "accounts.google.com")

        second = self.client.post(
            reverse("accounts:google_oauth_start"),
            {"intent": "auth", "source": "login", "next": "/packages/my/"},
        )
        self.assertEqual(second.status_code, 302)
        self.assertIn("Retry-After", second)
        self.assertEqual(
            second["Location"],
            f"{reverse('accounts:login')}?next=%2Fpackages%2Fmy%2F",
        )
