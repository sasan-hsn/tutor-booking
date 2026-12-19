import base64
import hashlib
import time
import uuid
from io import StringIO
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError
from django.test import Client, RequestFactory, TestCase, override_settings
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
    def test_verified_student_auto_links_preserves_password_and_profile(
        self, mock_exchange, mock_verify
    ):
        user = User.objects.create_user(
            username="pw_student",
            email="pwstudent@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            first_name="SavedFirst",
            last_name="SavedLast",
            timezone="Asia/Tokyo",
            is_email_verified=True,
        )
        deep_next = "/dashboard/student/booking/?lesson_option=trial"

        state, nonce = self._start_oauth(
            source="login", next_url=deep_next, tz="Europe/London"
        )
        mock_exchange.return_value = {"id_token": "jwt-link-verified"}
        mock_verify.return_value = _make_claims(
            sub="sub-link-verified",
            email="PWStudent@Gmail.com",
            nonce=nonce,
            given_name="GoogleFirst",
            family_name="GoogleLast",
        )
        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-link-verified"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], deep_next)
        self.assertEqual(resp.wsgi_request.user.pk, user.pk)

        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertTrue(user.has_usable_password())
        self.assertEqual(user.first_name, "SavedFirst")
        self.assertEqual(user.last_name, "SavedLast")
        self.assertEqual(user.timezone, "Asia/Tokyo")

        social = SocialAccount.objects.get(user=user)
        self.assertEqual(social.provider, SocialAccount.Provider.GOOGLE)
        self.assertEqual(social.provider_subject, "sub-link-verified")
        self.assertEqual(social.email_at_link, "pwstudent@gmail.com")
        self.assertIsNotNone(social.last_login_at)

        self.assertFalse(FunnelEvent.objects.filter(user=user).exists())
        self.assertEqual(len(mail.outbox), 0)

        # Existing password login still works after linking.
        self.client.logout()
        pw_login = self.client.post(
            reverse("accounts:login"),
            {"username": "pwstudent@gmail.com", "password": "Password123!"},
        )
        self.assertRedirects(pw_login, reverse("booking:student_dashboard"))
        self.assertEqual(pw_login.wsgi_request.user.pk, user.pk)

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_unverified_student_auto_links_clears_password_flushes_prior_session_and_emits_funnel_event(
        self, mock_exchange, mock_verify
    ):
        from accounts.legal import get_default_tenant

        user = User.objects.create_user(
            username="unverified_student",
            email="claimed@gmail.com",
            password="AttackerPassword123!",
            role=User.Role.STUDENT,
            first_name="OrigFirst",
            last_name="OrigLast",
            timezone="Asia/Tokyo",
            is_email_verified=False,
        )
        signup_visitor_id = uuid.uuid4()
        FunnelEvent.objects.create(
            tenant=get_default_tenant(),
            event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
            visitor_id=signup_visitor_id,
            user=user,
            event_date=user.date_joined.date(),
        )

        # Simulate an active prior session created with the unverified password.
        prior_client = Client()
        prior_login = prior_client.post(
            reverse("accounts:login"),
            {"username": "claimed@gmail.com", "password": "AttackerPassword123!"},
        )
        self.assertRedirects(prior_login, reverse("booking:student_dashboard"))
        self.assertEqual(
            prior_client.get(reverse("accounts:profile_settings")).status_code, 200
        )

        # Real email owner completes Google Sign-In in a separate session.
        state, nonce = self._start_oauth(source="login", tz="Europe/London")
        mock_exchange.return_value = {"id_token": "jwt-link-unverified"}
        mock_verify.return_value = _make_claims(
            sub="sub-link-unverified",
            email="claimed@gmail.com",
            nonce=nonce,
            given_name="GoogleFirst",
            family_name="GoogleLast",
        )
        cb_resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-link-unverified"},
        )
        self.assertRedirects(cb_resp, reverse("booking:student_dashboard"))

        # New Google session stays authenticated on subsequent requests.
        self.assertEqual(
            self.client.get(reverse("accounts:profile_settings")).status_code, 200
        )
        # Prior unverified session is invalidated.
        prior_after = prior_client.get(reverse("accounts:profile_settings"))
        self.assertEqual(prior_after.status_code, 302)
        self.assertTrue(prior_after["Location"].startswith(reverse("accounts:login")))

        user.refresh_from_db()
        self.assertTrue(user.is_email_verified)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.password.startswith("!"))
        self.assertEqual(user.first_name, "OrigFirst")
        self.assertEqual(user.last_name, "OrigLast")
        self.assertEqual(user.timezone, "Asia/Tokyo")

        social = SocialAccount.objects.get(user=user)
        self.assertEqual(social.provider, SocialAccount.Provider.GOOGLE)
        self.assertEqual(social.provider_subject, "sub-link-unverified")
        self.assertEqual(social.email_at_link, "claimed@gmail.com")
        self.assertIsNotNone(social.last_login_at)

        # Prior unverified password can no longer authenticate.
        pw_attempt = Client().post(
            reverse("accounts:login"),
            {"username": "claimed@gmail.com", "password": "AttackerPassword123!"},
        )
        self.assertEqual(pw_attempt.status_code, 200)
        self.assertFalse(pw_attempt.wsgi_request.user.is_authenticated)

        # email_verified FunnelEvent emitted with Google metadata; no duplicate signup_completed.
        self.assertEqual(
            FunnelEvent.objects.filter(
                user=user, event_name=FunnelEvent.EventName.SIGNUP_COMPLETED
            ).count(),
            1,
        )
        verified_events = FunnelEvent.objects.filter(
            user=user, event_name=FunnelEvent.EventName.EMAIL_VERIFIED
        )
        self.assertEqual(verified_events.count(), 1)
        verified_event = verified_events.get()
        self.assertEqual(verified_event.metadata.get("provider"), "google")
        self.assertEqual(verified_event.visitor_id, signup_visitor_id)

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_existing_student_linked_to_different_google_sub_rejected(
        self, mock_exchange, mock_verify
    ):
        for is_verified, email, orig_sub, new_sub in (
            (True, "linked_verified@gmail.com", "sub-v-orig", "sub-v-new"),
            (False, "linked_unverified@gmail.com", "sub-u-orig", "sub-u-new"),
        ):
            with self.subTest(is_verified=is_verified):
                user = User.objects.create_user(
                    username=f"linked_{is_verified}",
                    email=email,
                    password="Password123!",
                    role=User.Role.STUDENT,
                    is_email_verified=is_verified,
                )
                SocialAccount.objects.create(
                    user=user,
                    provider=SocialAccount.Provider.GOOGLE,
                    provider_subject=orig_sub,
                    email_at_link=email,
                )

                prior_client = Client()
                prior_client.post(
                    reverse("accounts:login"),
                    {"username": email, "password": "Password123!"},
                )

                state, nonce = self._start_oauth(source="login")
                mock_exchange.return_value = {"id_token": "jwt-sub-conflict"}
                mock_verify.return_value = _make_claims(
                    sub=new_sub, email=email, nonce=nonce
                )
                resp = self.client.get(
                    reverse("accounts:google_oauth_callback"),
                    {"state": state, "code": "code-sub-conflict"},
                    follow=True,
                )
                self.assertRedirects(resp, reverse("accounts:login"))
                self.assertContains(resp, "different Google account")
                self.assertFalse(resp.wsgi_request.user.is_authenticated)

                user.refresh_from_db()
                self.assertEqual(user.is_email_verified, is_verified)
                self.assertTrue(user.has_usable_password())
                self.assertEqual(
                    list(
                        SocialAccount.objects.filter(user=user).values_list(
                            "provider_subject", flat=True
                        )
                    ),
                    [orig_sub],
                )
                self.assertFalse(
                    FunnelEvent.objects.filter(
                        user=user, event_name=FunnelEvent.EventName.EMAIL_VERIFIED
                    ).exists()
                )
                self.assertEqual(
                    prior_client.get(reverse("accounts:profile_settings")).status_code,
                    200,
                )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_existing_inactive_student_email_match_rejected_without_mutation(
        self, mock_exchange, mock_verify
    ):
        for is_verified, email, sub in (
            (False, "inactive_unverified@gmail.com", "sub-inact-u"),
            (True, "inactive_verified@gmail.com", "sub-inact-v"),
        ):
            with self.subTest(is_verified=is_verified):
                user = User.objects.create_user(
                    username=f"inactive_match_{is_verified}",
                    email=email,
                    password="Password123!",
                    role=User.Role.STUDENT,
                    is_active=False,
                    is_email_verified=is_verified,
                )
                state, nonce = self._start_oauth(source="login")
                mock_exchange.return_value = {"id_token": "jwt-inact"}
                mock_verify.return_value = _make_claims(
                    sub=sub, email=email, nonce=nonce
                )
                resp = self.client.get(
                    reverse("accounts:google_oauth_callback"),
                    {"state": state, "code": "code-inact"},
                    follow=True,
                )
                self.assertRedirects(resp, reverse("accounts:login"))
                self.assertContains(resp, "This account is inactive.")
                self.assertFalse(resp.wsgi_request.user.is_authenticated)

                user.refresh_from_db()
                self.assertFalse(user.is_active)
                self.assertEqual(user.is_email_verified, is_verified)
                self.assertTrue(user.has_usable_password())
                self.assertFalse(SocialAccount.objects.filter(user=user).exists())
                self.assertFalse(
                    FunnelEvent.objects.filter(
                        user=user, event_name=FunnelEvent.EventName.EMAIL_VERIFIED
                    ).exists()
                )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_existing_teacher_staff_and_superuser_email_match_rejected(
        self, mock_exchange, mock_verify
    ):
        staff_student = User.objects.create_user(
            username="staff_student",
            email="staffstudent@gmail.com",
            password="StaffPassword123!",
            role=User.Role.STUDENT,
            is_staff=True,
            is_email_verified=False,
        )
        superuser_student = User.objects.create_user(
            username="super_student",
            email="superstudent@gmail.com",
            password="SuperPassword123!",
            role=User.Role.STUDENT,
            is_superuser=True,
            is_email_verified=False,
        )

        for target_user, sub in (
            (self.teacher_user, "sub-priv-teacher"),
            (staff_student, "sub-priv-staff"),
            (superuser_student, "sub-priv-super"),
        ):
            with self.subTest(username=target_user.username):
                was_verified = target_user.is_email_verified
                state, nonce = self._start_oauth(source="login")
                mock_exchange.return_value = {"id_token": "jwt-priv"}
                mock_verify.return_value = _make_claims(
                    sub=sub, email=target_user.email, nonce=nonce
                )
                resp = self.client.get(
                    reverse("accounts:google_oauth_callback"),
                    {"state": state, "code": "code-priv"},
                    follow=True,
                )
                self.assertRedirects(resp, reverse("accounts:login"))
                self.assertContains(resp, "Please sign in with your password.")
                self.assertNotContains(resp, "already exists")
                self.assertFalse(resp.wsgi_request.user.is_authenticated)

                target_user.refresh_from_db()
                self.assertEqual(target_user.is_email_verified, was_verified)
                self.assertTrue(target_user.has_usable_password())
                self.assertFalse(
                    SocialAccount.objects.filter(user=target_user).exists()
                )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_pending_email_collision_rejected_without_clearing_reservation(
        self, mock_exchange, mock_verify
    ):
        holder = User.objects.create_user(
            username="pending_holder",
            email="holder@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="reserved@gmail.com",
            is_email_verified=True,
        )
        overlap_owner = User.objects.create_user(
            username="overlap_owner",
            email="overlap@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        overlap_holder = User.objects.create_user(
            username="overlap_holder",
            email="other@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="overlap@gmail.com",
            is_email_verified=True,
        )
        moving_student = User.objects.create_user(
            username="moving_student",
            email="moving@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="moving-new@outlook.com",
            is_email_verified=True,
        )

        # Case 1 & 2: Google email matches a pending_email reservation.
        for target_email, sub, pending_user in (
            ("reserved@gmail.com", "sub-pending-only", holder),
            ("overlap@gmail.com", "sub-pending-overlap", overlap_holder),
        ):
            with self.subTest(target_email=target_email):
                state, nonce = self._start_oauth(source="login")
                mock_exchange.return_value = {"id_token": "jwt-pending"}
                mock_verify.return_value = _make_claims(
                    sub=sub, email=target_email, nonce=nonce
                )
                resp = self.client.get(
                    reverse("accounts:google_oauth_callback"),
                    {"state": state, "code": "code-pending"},
                    follow=True,
                )
                self.assertRedirects(resp, reverse("accounts:login"))
                self.assertContains(resp, "pending email change")
                self.assertFalse(resp.wsgi_request.user.is_authenticated)
                self.assertFalse(
                    SocialAccount.objects.filter(provider_subject=sub).exists()
                )
                pending_user.refresh_from_db()
                self.assertEqual(pending_user.pending_email, target_email)

        self.assertFalse(User.objects.filter(email="reserved@gmail.com").exists())
        self.assertFalse(SocialAccount.objects.filter(user=overlap_owner).exists())

        # Case 3: Matching active email succeeds when user's pending_email is a different address.
        state, nonce = self._start_oauth(source="login")
        mock_exchange.return_value = {"id_token": "jwt-moving"}
        mock_verify.return_value = _make_claims(
            sub="sub-moving", email="moving@gmail.com", nonce=nonce
        )
        moving_resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-moving"},
        )
        self.assertRedirects(moving_resp, reverse("booking:student_dashboard"))
        moving_student.refresh_from_db()
        self.assertEqual(moving_student.pending_email, "moving-new@outlook.com")
        self.assertTrue(
            SocialAccount.objects.filter(
                user=moving_student, provider_subject="sub-moving"
            ).exists()
        )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_gmail_dot_and_plus_variants_stay_distinct_and_trial_claim_applies(
        self, mock_exchange, mock_verify
    ):
        from accounts.legal import get_default_tenant
        from accounts.utils import compute_canonical_email_hash
        from booking.models import TrialClaim
        from booking.services import is_trial_eligible

        teacher_profile = TeacherProfile.objects.get(user=self.teacher_user)
        tenant = get_default_tenant()

        original_student = User.objects.create_user(
            username="alice_orig",
            email="alice@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        TrialClaim.objects.create(
            tenant=tenant,
            canonical_email_hash=compute_canonical_email_hash("alice@gmail.com"),
            status=TrialClaim.Status.CONSUMED,
        )

        # Dot + plus-tag variant creates a distinct account (never fuzzy-merged).
        state, nonce = self._start_oauth(source="student_signup")
        mock_exchange.return_value = {"id_token": "jwt-variant"}
        mock_verify.return_value = _make_claims(
            sub="sub-variant", email="a.lice+study@gmail.com", nonce=nonce
        )
        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-variant"},
        )
        self.assertRedirects(resp, reverse("booking:student_dashboard"))

        variant_user = User.objects.get(email="a.lice+study@gmail.com")
        self.assertNotEqual(variant_user.pk, original_student.pk)
        self.assertFalse(SocialAccount.objects.filter(user=original_student).exists())
        self.assertTrue(
            SocialAccount.objects.filter(
                user=variant_user, provider_subject="sub-variant"
            ).exists()
        )
        # TrialClaim canonical deduplication still blocks Trial Lesson eligibility.
        self.assertFalse(is_trial_eligible(teacher_profile, variant_user))

        # Control: unrelated Gmail account remains trial-eligible.
        unrelated_user = User.objects.create_user(
            username="bob_unrelated",
            email="bob@gmail.com",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.assertTrue(is_trial_eligible(teacher_profile, unrelated_user))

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

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    @patch("accounts.views.SocialAccount.objects.create")
    def test_integrity_error_race_during_existing_student_linking_rolls_back(
        self, mock_create, mock_exchange, mock_verify
    ):
        user = User.objects.create_user(
            username="race_unverified",
            email="race_existing@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=False,
        )
        prior_client = Client()
        prior_client.post(
            reverse("accounts:login"),
            {"username": "race_existing@gmail.com", "password": "Password123!"},
        )
        self.assertEqual(
            prior_client.get(reverse("accounts:profile_settings")).status_code, 200
        )

        state, nonce = self._start_oauth(source="login")
        mock_exchange.return_value = {"id_token": "jwt-race-existing"}
        mock_verify.return_value = _make_claims(
            sub="sub-race-existing", email="race_existing@gmail.com", nonce=nonce
        )
        mock_create.side_effect = IntegrityError("duplicate key")

        resp = self.client.get(
            reverse("accounts:google_oauth_callback"),
            {"state": state, "code": "code-race-existing"},
            follow=True,
        )
        self.assertRedirects(resp, reverse("accounts:login"))
        self.assertContains(resp, "another request ran at the same time")
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

        user.refresh_from_db()
        self.assertFalse(user.is_email_verified)
        self.assertTrue(user.has_usable_password())
        self.assertFalse(SocialAccount.objects.filter(user=user).exists())
        self.assertFalse(
            FunnelEvent.objects.filter(
                user=user, event_name=FunnelEvent.EventName.EMAIL_VERIFIED
            ).exists()
        )
        # Prior session remains active because transaction rolled back before session flush.
        self.assertEqual(
            prior_client.get(reverse("accounts:profile_settings")).status_code, 200
        )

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


@override_settings(**GOOGLE_ENABLED_SETTINGS)
class GoogleOAuthLinkAndDisconnectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="mary_link_teacher",
            email="mary_link@example.com",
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

    def test_link_start_requires_student_without_affecting_auth_flow(self):
        start_url = reverse("accounts:google_oauth_start")

        anon_link = self.client.post(
            start_url,
            {"intent": "link", "source": "settings"},
        )
        self.assertEqual(anon_link.status_code, 302)
        self.assertTrue(
            anon_link["Location"].startswith(
                f"{reverse('accounts:login')}?next={start_url}"
            )
        )

        # Anonymous intent=auth stays unaffected.
        anon_auth = self.client.post(
            start_url,
            {"intent": "auth", "source": "login"},
        )
        self.assertEqual(anon_auth.status_code, 302)
        self.assertEqual(urlparse(anon_auth["Location"]).netloc, "accounts.google.com")

        # Teacher posting intent=link is forbidden (403).
        teacher_client = Client()
        teacher_client.force_login(self.teacher_user)
        teacher_link = teacher_client.post(
            start_url,
            {"intent": "link", "source": "settings"},
        )
        self.assertEqual(teacher_link.status_code, 403)

    def test_link_start_conditional_login_hint_and_guards(self):
        start_url = reverse("accounts:google_oauth_start")

        # Non-Gmail student: login_hint omitted, expected_user_id recorded.
        outlook_student = User.objects.create_user(
            username="outlook_link",
            email="student@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        client = Client()
        client.force_login(outlook_student)
        resp = client.post(start_url, {"intent": "link", "source": "settings"})
        self.assertEqual(resp.status_code, 302)
        parsed = urlparse(resp["Location"])
        self.assertEqual(parsed.netloc, "accounts.google.com")
        query = parse_qs(parsed.query)
        self.assertNotIn("login_hint", query)
        state = query["state"][0]
        entry = client.session[OAUTH_SESSION_KEY][state]
        self.assertEqual(entry["intent"], "link")
        self.assertEqual(entry["source"], "settings")
        self.assertEqual(entry["expected_user_id"], outlook_student.pk)

        # Gmail / Googlemail (including uppercase email in DB): login_hint included lowercased.
        for idx, raw_email, expected_hint in (
            (1, "Alice@Gmail.COM", "alice@gmail.com"),
            (2, "Bob@GoogleMail.COM", "bob@googlemail.com"),
        ):
            with self.subTest(raw_email=raw_email):
                gmail_student = User.objects.create_user(
                    username=f"gmail_link_{idx}",
                    email=f"temp{idx}@example.com",
                    password="Password123!",
                    role=User.Role.STUDENT,
                    is_email_verified=True,
                )
                User.objects.filter(pk=gmail_student.pk).update(email=raw_email)
                g_client = Client()
                g_client.force_login(gmail_student)
                g_resp = g_client.post(
                    start_url, {"intent": "link", "source": "settings"}
                )
                self.assertEqual(g_resp.status_code, 302)
                g_query = parse_qs(urlparse(g_resp["Location"]).query)
                self.assertEqual(g_query.get("login_hint"), [expected_hint])

        # Already-linked student rejected back to Account Settings with no state stored.
        SocialAccount.objects.create(
            user=outlook_student,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-already-linked",
            email_at_link="already@gmail.com",
        )
        linked_client = Client()
        linked_client.force_login(outlook_student)
        already_resp = linked_client.post(
            start_url, {"intent": "link", "source": "settings"}, follow=True
        )
        self.assertRedirects(already_resp, reverse("accounts:profile_settings"))
        self.assertContains(already_resp, "already connected")
        self.assertNotIn(OAUTH_SESSION_KEY, linked_client.session)

        # Privileged student-role account rejected cleanly.
        staff_student = User.objects.create_user(
            username="staff_link_student",
            email="stafflink@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_staff=True,
            is_email_verified=True,
        )
        staff_client = Client()
        staff_client.force_login(staff_student)
        staff_resp = staff_client.post(
            start_url, {"intent": "link", "source": "settings"}, follow=True
        )
        self.assertRedirects(staff_resp, reverse("accounts:profile_settings"))
        self.assertContains(staff_resp, "Please sign in with your password.")
        self.assertNotIn(OAUTH_SESSION_KEY, staff_client.session)

        # Kill-switch blocks authenticated link start cleanly while keeping @student_required.
        unlinked_student = User.objects.create_user(
            username="unlinked_killswitch",
            email="killswitch@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        with override_settings(GOOGLE_OAUTH_ENABLED=False):
            anon_resp = Client().post(
                start_url, {"intent": "link", "source": "settings"}
            )
            self.assertEqual(anon_resp.status_code, 302)
            self.assertTrue(
                anon_resp["Location"].startswith(
                    f"{reverse('accounts:login')}?next={start_url}"
                )
            )
            t_client = Client()
            t_client.force_login(self.teacher_user)
            self.assertEqual(
                t_client.post(
                    start_url, {"intent": "link", "source": "settings"}
                ).status_code,
                403,
            )
            ks_client = Client()
            ks_client.force_login(unlinked_student)
            ks_resp = ks_client.post(
                start_url, {"intent": "link", "source": "settings"}, follow=True
            )
            self.assertRedirects(ks_resp, reverse("accounts:profile_settings"))
            self.assertContains(ks_resp, "currently unavailable")
            self.assertNotIn(OAUTH_SESSION_KEY, ks_client.session)

        # Rate limiting redirects back to Account Settings with Retry-After.
        cache.clear()
        with override_settings(
            GOOGLE_OAUTH_IP_LIMIT=1, GOOGLE_OAUTH_IP_WINDOW_SECONDS=900
        ):
            rl_client = Client()
            rl_client.force_login(unlinked_student)
            first = rl_client.post(start_url, {"intent": "link", "source": "settings"})
            self.assertEqual(urlparse(first["Location"]).netloc, "accounts.google.com")
            second = rl_client.post(start_url, {"intent": "link", "source": "settings"})
            self.assertEqual(second.status_code, 302)
            self.assertIn("Retry-After", second)
            self.assertEqual(second["Location"], reverse("accounts:profile_settings"))

    def _start_link(self, client):
        resp = client.post(
            reverse("accounts:google_oauth_start"),
            {"intent": "link", "source": "settings"},
        )
        self.assertEqual(resp.status_code, 302)
        parsed = urlparse(resp["Location"])
        self.assertEqual(parsed.netloc, "accounts.google.com")
        query = parse_qs(parsed.query)
        return query["state"][0], query["nonce"][0]

    @patch("accounts.oauth.id_token.verify_oauth2_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_link_callback_links_external_gmail_and_returns_errors_to_settings(
        self, mock_exchange, mock_verify_token
    ):
        student = User.objects.create_user(
            username="outlook_cb",
            email="student@outlook.com",
            first_name="OrigFirst",
            last_name="OrigLast",
            password="Password123!",
            role=User.Role.STUDENT,
            timezone="Asia/Tokyo",
            is_email_verified=True,
        )
        client = Client()
        client.force_login(student)
        cb_url = reverse("accounts:google_oauth_callback")

        # Consent cancel returns cleanly to Account Settings.
        cancel_state, _ = self._start_link(client)
        cancel_resp = client.get(
            cb_url, {"state": cancel_state, "error": "access_denied"}, follow=True
        )
        self.assertRedirects(cancel_resp, reverse("accounts:profile_settings"))
        self.assertContains(cancel_resp, "cancelled")
        self.assertFalse(SocialAccount.objects.filter(user=student).exists())

        # OAuth provider error returns cleanly to Account Settings.
        err_state, _ = self._start_link(client)
        err_resp = client.get(
            cb_url, {"state": err_state, "error": "server_error"}, follow=True
        )
        self.assertRedirects(err_resp, reverse("accounts:profile_settings"))
        self.assertContains(err_resp, "could not be completed")
        self.assertFalse(SocialAccount.objects.filter(user=student).exists())

        # Unverified Google email (email_verified=False) is rejected back to Account Settings.
        unv_state, unv_nonce = self._start_link(client)
        mock_exchange.return_value = {"id_token": "jwt-unverified"}
        mock_verify_token.return_value = _make_claims(
            sub="sub-unv",
            email="unverified@gmail.com",
            email_verified=False,
            nonce=unv_nonce,
        )
        unv_resp = client.get(
            cb_url, {"state": unv_state, "code": "code-unv"}, follow=True
        )
        self.assertRedirects(unv_resp, reverse("accounts:profile_settings"))
        self.assertContains(unv_resp, "must be verified")
        self.assertFalse(SocialAccount.objects.filter(user=student).exists())

        # Token exchange failure returns cleanly to Account Settings.
        ex_state, _ = self._start_link(client)
        mock_exchange.side_effect = GoogleOAuthError(
            "token_exchange_failed",
            "Could not reach Google to finish signing in. Please try again.",
        )
        ex_resp = client.get(
            cb_url, {"state": ex_state, "code": "code-ex"}, follow=True
        )
        self.assertRedirects(ex_resp, reverse("accounts:profile_settings"))
        self.assertContains(ex_resp, "Could not reach Google")
        mock_exchange.side_effect = None

        # Verified external Gmail links cleanly without modifying profile fields.
        ok_state, ok_nonce = self._start_link(client)
        mock_exchange.return_value = {"id_token": "jwt-ext-ok"}
        mock_verify_token.return_value = _make_claims(
            sub="sub-ext-gmail",
            email="Separate.Gmail@Gmail.COM",
            email_verified=True,
            nonce=ok_nonce,
            given_name="NewFirst",
            family_name="NewLast",
        )
        ok_resp = client.get(
            cb_url, {"state": ok_state, "code": "code-ok"}, follow=True
        )
        self.assertRedirects(ok_resp, reverse("accounts:profile_settings"))
        self.assertContains(ok_resp, "connected")

        student.refresh_from_db()
        self.assertEqual(student.email, "student@outlook.com")
        self.assertEqual(student.first_name, "OrigFirst")
        self.assertEqual(student.last_name, "OrigLast")
        self.assertEqual(student.timezone, "Asia/Tokyo")
        self.assertTrue(student.is_email_verified)
        self.assertTrue(student.check_password("Password123!"))

        social = SocialAccount.objects.get(user=student)
        self.assertEqual(social.provider, SocialAccount.Provider.GOOGLE)
        self.assertEqual(social.provider_subject, "sub-ext-gmail")
        self.assertEqual(social.email_at_link, "separate.gmail@gmail.com")
        self.assertIsNone(social.last_login_at)

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_link_callback_cross_session_abort_and_role_guard(
        self, mock_exchange, mock_verify
    ):
        student_a = User.objects.create_user(
            username="link_student_a",
            email="studenta@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        student_b = User.objects.create_user(
            username="link_student_b",
            email="studentb@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        cb_url = reverse("accounts:google_oauth_callback")

        # Logged out before callback: abort with error message and zero mutation.
        anon_client = Client()
        session = anon_client.session
        store_pending_oauth_state(
            session,
            state="state-logged-out",
            nonce="nonce-logged-out",
            code_verifier="verifier-logged-out",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=student_a.pk,
        )
        session.save()
        out_resp = anon_client.get(
            cb_url, {"state": "state-logged-out", "code": "code-out"}, follow=True
        )
        self.assertRedirects(out_resp, reverse("accounts:login"))
        self.assertContains(out_resp, "session changed")
        self.assertFalse(SocialAccount.objects.filter(user=student_a).exists())
        mock_exchange.assert_not_called()

        # Switched to another student before callback: abort with error and zero mutation.
        switch_client = Client()
        switch_client.force_login(student_b)
        session = switch_client.session
        store_pending_oauth_state(
            session,
            state="state-switched",
            nonce="nonce-switched",
            code_verifier="verifier-switched",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=student_a.pk,
        )
        session.save()
        sw_resp = switch_client.get(
            cb_url, {"state": "state-switched", "code": "code-sw"}, follow=True
        )
        self.assertRedirects(sw_resp, reverse("accounts:profile_settings"))
        self.assertContains(sw_resp, "session changed")
        self.assertFalse(SocialAccount.objects.filter(user=student_a).exists())
        self.assertFalse(SocialAccount.objects.filter(user=student_b).exists())
        mock_exchange.assert_not_called()

        # Switched to Teacher before callback: abort cleanly with error and zero mutation.
        t_switch_client = Client()
        t_switch_client.force_login(self.teacher_user)
        session = t_switch_client.session
        store_pending_oauth_state(
            session,
            state="state-teacher-switch",
            nonce="nonce-teacher-switch",
            code_verifier="verifier-teacher-switch",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=student_a.pk,
        )
        session.save()
        tsw_resp = t_switch_client.get(
            cb_url,
            {"state": "state-teacher-switch", "code": "code-tsw"},
            follow=True,
        )
        self.assertRedirects(tsw_resp, reverse("accounts:login"))
        self.assertContains(tsw_resp, "session changed")
        self.assertFalse(SocialAccount.objects.filter(user=student_a).exists())
        self.assertFalse(SocialAccount.objects.filter(user=self.teacher_user).exists())

        # Teacher matching expected_user_id is rejected by @student_required (403).
        t_client = Client()
        t_client.force_login(self.teacher_user)
        session = t_client.session
        store_pending_oauth_state(
            session,
            state="state-teacher-own",
            nonce="nonce-teacher-own",
            code_verifier="verifier-teacher-own",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=self.teacher_user.pk,
        )
        session.save()
        t_resp = t_client.get(
            cb_url, {"state": "state-teacher-own", "code": "code-t-own"}
        )
        self.assertEqual(t_resp.status_code, 403)
        self.assertFalse(SocialAccount.objects.filter(user=self.teacher_user).exists())

        # Consent cancellation when logged out returns cleanly to login without mutation.
        cancel_out_client = Client()
        session = cancel_out_client.session
        store_pending_oauth_state(
            session,
            state="state-cancel-out",
            nonce="nonce-cancel-out",
            code_verifier="verifier-cancel-out",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=student_a.pk,
        )
        session.save()
        cancel_out_resp = cancel_out_client.get(
            cb_url,
            {"state": "state-cancel-out", "error": "access_denied"},
            follow=True,
        )
        self.assertRedirects(cancel_out_resp, reverse("accounts:login"))
        self.assertContains(cancel_out_resp, "cancelled")

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_link_callback_rejects_already_linked_and_collisions(
        self, mock_exchange, mock_verify
    ):
        linker = User.objects.create_user(
            username="linker_collision",
            email="linker@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="linker-own-pending@gmail.com",
            is_email_verified=True,
        )
        sub_owner = User.objects.create_user(
            username="sub_owner",
            email="subowner@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        SocialAccount.objects.create(
            user=sub_owner,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-taken",
            email_at_link="subowner@gmail.com",
        )
        email_owner = User.objects.create_user(
            username="email_owner",
            email="other-active@gmail.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        pending_owner = User.objects.create_user(
            username="pending_owner",
            email="pendingowner@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            pending_email="other-pending@gmail.com",
            is_email_verified=True,
        )
        # Ensure case-insensitive checks even with mixed-case rows in DB.
        User.objects.filter(pk=email_owner.pk).update(email="Other-Active@Gmail.COM")
        User.objects.filter(pk=pending_owner.pk).update(
            pending_email="Other-Pending@Gmail.COM"
        )

        client = Client()
        client.force_login(linker)
        cb_url = reverse("accounts:google_oauth_callback")

        collision_cases = [
            ("sub-taken", "fresh@gmail.com", "already linked to another account"),
            (
                "sub-free-1",
                "other-active@gmail.com",
                "already associated with another account",
            ),
            (
                "sub-free-2",
                "OTHER-PENDING@GMAIL.COM",
                "already associated with another account",
            ),
        ]
        for sub, email, expected_fragment in collision_cases:
            with self.subTest(sub=sub, email=email):
                state, nonce = self._start_link(client)
                mock_exchange.return_value = {"id_token": f"jwt-{sub}"}
                mock_verify.return_value = _make_claims(
                    sub=sub, email=email, nonce=nonce
                )
                resp = client.get(cb_url, {"state": state, "code": "c"}, follow=True)
                self.assertRedirects(resp, reverse("accounts:profile_settings"))
                self.assertContains(resp, expected_fragment)
                self.assertFalse(SocialAccount.objects.filter(user=linker).exists())

        # Matching the student's own pending_email is allowed.
        own_state, own_nonce = self._start_link(client)
        mock_exchange.return_value = {"id_token": "jwt-own-pending"}
        mock_verify.return_value = _make_claims(
            sub="sub-own-pending",
            email="LINKER-OWN-PENDING@GMAIL.COM",
            nonce=own_nonce,
        )
        own_resp = client.get(
            cb_url, {"state": own_state, "code": "code-own"}, follow=True
        )
        self.assertRedirects(own_resp, reverse("accounts:profile_settings"))
        self.assertContains(own_resp, "connected")
        self.assertTrue(
            SocialAccount.objects.filter(
                user=linker, provider_subject="sub-own-pending"
            ).exists()
        )

        # Already-linked user completing a stale link state from another tab is rejected.
        stale_client = Client()
        stale_client.force_login(linker)
        session = stale_client.session
        store_pending_oauth_state(
            session,
            state="state-stale-already-linked",
            nonce="nonce-stale-already-linked",
            code_verifier="verifier-stale-already-linked",
            intent="link",
            source="settings",
            next_url="",
            timezone_name="UTC",
            expected_user_id=linker.pk,
        )
        session.save()
        mock_exchange.return_value = {"id_token": "jwt-stale"}
        mock_verify.return_value = _make_claims(
            sub="sub-second",
            email="second@gmail.com",
            nonce="nonce-stale-already-linked",
        )
        stale_resp = stale_client.get(
            cb_url,
            {"state": "state-stale-already-linked", "code": "code-stale"},
            follow=True,
        )
        self.assertRedirects(stale_resp, reverse("accounts:profile_settings"))
        self.assertContains(stale_resp, "already connected")
        self.assertEqual(
            SocialAccount.objects.get(user=linker).provider_subject, "sub-own-pending"
        )

    @patch("accounts.views.verify_google_id_token")
    @patch("accounts.views.exchange_code_for_tokens")
    def test_link_callback_integrity_error_recovers_via_savepoint(
        self, mock_exchange, mock_verify
    ):
        existing_owner = User.objects.create_user(
            username="link_existing_owner",
            email="linkexistingowner@example.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        SocialAccount.objects.create(
            user=existing_owner,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-existing-db",
            email_at_link="existingowner@gmail.com",
        )
        student = User.objects.create_user(
            username="link_racer",
            email="linkracer@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        client = Client()
        client.force_login(student)
        state, nonce = self._start_link(client)
        mock_exchange.return_value = {"id_token": "jwt-link-race"}
        mock_verify.return_value = _make_claims(
            sub="sub-link-race", email="racer@gmail.com", nonce=nonce
        )

        # Trigger a real PostgreSQL UniqueViolation inside the inner savepoint.
        orig_create = SocialAccount.objects.create

        def _force_db_unique_violation(**kwargs):
            return orig_create(**{**kwargs, "provider_subject": "sub-existing-db"})

        with patch.object(
            SocialAccount.objects,
            "create",
            side_effect=_force_db_unique_violation,
        ):
            resp = client.get(
                reverse("accounts:google_oauth_callback"),
                {"state": state, "code": "code-link-race"},
                follow=True,
            )
        self.assertRedirects(resp, reverse("accounts:profile_settings"))
        self.assertContains(resp, "another request ran at the same time")
        self.assertFalse(SocialAccount.objects.filter(user=student).exists())

    def test_google_disconnect_guards_csrf_and_works_when_oauth_disabled(self):
        disconnect_url = reverse("accounts:google_oauth_disconnect")

        # Anonymous redirects to login; teacher gets 403.
        anon_resp = self.client.post(disconnect_url)
        self.assertEqual(anon_resp.status_code, 302)
        self.assertTrue(
            anon_resp["Location"].startswith(
                f"{reverse('accounts:login')}?next={disconnect_url}"
            )
        )
        teacher_client = Client()
        teacher_client.force_login(self.teacher_user)
        self.assertEqual(teacher_client.post(disconnect_url).status_code, 403)

        # GET rejected with 405.
        pw_student = User.objects.create_user(
            username="pw_disconnect",
            email="pwdisc@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        pw_client = Client()
        pw_client.force_login(pw_student)
        self.assertEqual(pw_client.get(disconnect_url).status_code, 405)

        # CSRF enforced.
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(pw_student)
        self.assertEqual(csrf_client.post(disconnect_url).status_code, 403)

        # Posting when not linked fails gracefully without HTTP 500.
        not_linked_resp = pw_client.post(disconnect_url, follow=True)
        self.assertRedirects(not_linked_resp, reverse("accounts:profile_settings"))
        self.assertContains(not_linked_resp, "not currently connected")

        # Passwordless (Google-only) student is blocked from disconnecting.
        google_only = User.objects.create_user(
            username="google_only_disc",
            email="gonly@gmail.com",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        google_only.set_unusable_password()
        google_only.save(update_fields=["password"])
        SocialAccount.objects.create(
            user=google_only,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-gonly",
            email_at_link="gonly@gmail.com",
        )
        go_client = Client()
        go_client.force_login(google_only)
        blocked_resp = go_client.post(disconnect_url, follow=True)
        self.assertRedirects(blocked_resp, reverse("accounts:profile_settings"))
        self.assertContains(blocked_resp, "Set a password")
        self.assertTrue(SocialAccount.objects.filter(user=google_only).exists())

        # Password-enabled linked student can disconnect even when GOOGLE_OAUTH_ENABLED=False.
        SocialAccount.objects.create(
            user=pw_student,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-pw-disc",
            email_at_link="pwdisc.alt@gmail.com",
        )
        with override_settings(GOOGLE_OAUTH_ENABLED=False):
            ok_resp = pw_client.post(disconnect_url, follow=True)
        self.assertRedirects(ok_resp, reverse("accounts:profile_settings"))
        self.assertContains(ok_resp, "disconnected")
        self.assertFalse(SocialAccount.objects.filter(user=pw_student).exists())
        pw_student.refresh_from_db()
        self.assertEqual(pw_student.email, "pwdisc@outlook.com")
        self.assertTrue(pw_student.is_email_verified)
        self.assertTrue(pw_student.check_password("Password123!"))

    def test_connected_sign_in_methods_card_states_and_error_alert_class(self):
        from django.template.loader import render_to_string

        settings_url = reverse("accounts:profile_settings")
        start_url = reverse("accounts:google_oauth_start")
        disconnect_url = reverse("accounts:google_oauth_disconnect")

        student = User.objects.create_user(
            username="card_student",
            email="card@outlook.com",
            password="Password123!",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        client = Client()
        client.force_login(student)

        # Unlinked + OAuth enabled: shows Not connected + Connect form.
        unlinked_on = client.get(settings_url)
        self.assertContains(unlinked_on, "Connected Sign-In Methods")
        self.assertContains(unlinked_on, "Not connected")
        self.assertContains(unlinked_on, start_url)
        self.assertContains(unlinked_on, 'name="intent" value="link"')
        self.assertContains(unlinked_on, 'name="source" value="settings"')
        self.assertNotContains(unlinked_on, disconnect_url)

        # Unlinked + OAuth disabled: hides Connect control.
        with override_settings(GOOGLE_OAUTH_ENABLED=False):
            unlinked_off = client.get(settings_url)
        self.assertContains(unlinked_off, "Connected Sign-In Methods")
        self.assertContains(unlinked_off, "Not connected")
        self.assertNotContains(unlinked_off, start_url)
        self.assertNotContains(unlinked_off, disconnect_url)

        # Linked + password enabled + OAuth disabled: still shows status, email_at_link, enabled Disconnect.
        SocialAccount.objects.create(
            user=student,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-card-linked",
            email_at_link="card.linked@gmail.com",
        )
        with override_settings(GOOGLE_OAUTH_ENABLED=False):
            linked_off = client.get(settings_url)
        self.assertContains(linked_off, "Connected")
        self.assertContains(linked_off, "card.linked@gmail.com")
        self.assertContains(linked_off, disconnect_url)
        self.assertNotContains(linked_off, start_url)
        self.assertNotContains(linked_off, "Set a password before disconnecting Google")

        # Linked + passwordless: Disconnect button disabled with explanation.
        google_only = User.objects.create_user(
            username="card_google_only",
            email="cardonly@gmail.com",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        google_only.set_unusable_password()
        google_only.save(update_fields=["password"])
        SocialAccount.objects.create(
            user=google_only,
            provider=SocialAccount.Provider.GOOGLE,
            provider_subject="sub-card-only",
            email_at_link="cardonly@gmail.com",
        )
        go_client = Client()
        go_client.force_login(google_only)
        go_resp = go_client.get(settings_url)
        self.assertContains(go_resp, "cardonly@gmail.com")
        self.assertContains(go_resp, "Set a password before disconnecting Google")
        self.assertContains(go_resp, 'disabled aria-disabled="true"')

        # Error flash messages render with Bootstrap alert-danger (not alert-error).
        err_resp = go_client.post(disconnect_url, follow=True)
        self.assertContains(err_resp, "alert-danger")
        self.assertNotContains(err_resp, "alert-error")

        # Non-student users do not see the Connected Sign-In Methods card if template is shared.
        from accounts.forms import StudentProfileSettingsForm, StyledPasswordChangeForm

        rf = RequestFactory()
        t_req = rf.get(settings_url)
        t_req.user = self.teacher_user
        rendered = render_to_string(
            "accounts/profile_settings.html",
            {
                "form": StudentProfileSettingsForm(user=self.teacher_user),
                "password_form": StyledPasswordChangeForm(self.teacher_user),
                "deactivation_blockers": [],
                "can_deactivate": True,
                "google_oauth_enabled": True,
                "google_social_account": None,
                "has_usable_password": True,
            },
            request=t_req,
        )
        self.assertNotIn("Connected Sign-In Methods", rendered)
