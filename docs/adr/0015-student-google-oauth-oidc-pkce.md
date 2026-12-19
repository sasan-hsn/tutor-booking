# 15. Student-Only Google OAuth 2.0 / OIDC with Lightweight google-auth + PKCE

Date: 2026-12-19

## Status

Accepted — supersedes Decision #3 ("Google OAuth Remains Deferred") of [ADR 0012](0012-streamlined-student-signup-and-email-login.md).

## Context

Visitors browsing public storefront pages (such as the landing page, Visual Guide, or Availability Preview) previously had to manually complete name, email, password, and email verification before confirming a lesson booking or purchasing a Lesson Package. Streamlined Student Sign Up (ADR 0012) reduced form fields, yet learners with verified Google accounts still faced unnecessary typing and inbox verification friction.

Introducing Google Sign-In/Sign-Up needed to coexist cleanly with Django's session-based auth (`ModelBackend`), email-or-username login, `Pending Email Change` reservations, pre-account-takeover risks on `Unverified User` accounts, `Trial Claim` anti-abuse rules (ADR 0013), password-gated account settings and deactivation, multi-host reverse-proxy redirects, and first-party `FunnelEvent` analytics (ADR 0014)—without pulling in a heavy social-auth framework or a second authentication backend. Teacher, staff, and superuser accounts remain password-based in v1 to preserve strict privileged-account security boundaries.

## Decision

### 1. Lightweight `google-auth` + OIDC Authorization Code Flow with PKCE

- **No `django-allauth`, no second auth backend**: Depend solely on `google-auth==2.63.7` (alongside existing `requests==2.34.2`) in `accounts/oauth.py` and keep Django's session-based auth with `django.contrib.auth.backends.ModelBackend`.
- **Strict OIDC + PKCE parameters**: Request only `openid email profile` scopes with `prompt=select_account`, PKCE `S256` (`code_verifier` / `code_challenge`), cryptographically random `state` (constant-time `hmac.compare_digest`, 600s TTL, bounded to 5 concurrent pending entries per session for multi-tab safety), and OIDC `nonce` (constant-time verified).
- **Canonical callback URI & bounded HTTP verification**: Build `redirect_uri` strictly from `settings.SITE_URL` (`reverse("accounts:google_oauth_callback")`)—never from `request.get_host()`. Apply a 10s HTTP timeout to both the token exchange (`https://oauth2.googleapis.com/token`) and ID token verification (`google.oauth2.id_token.verify_oauth2_token`, 10s clock skew). Require `iss` in `{"accounts.google.com", "https://accounts.google.com"}`, `aud == GOOGLE_OAUTH_CLIENT_ID`, non-empty `sub`, matching `nonce`, non-empty `email`, and strict `email_verified is True`.
- **Linked Identity persistence (`accounts.SocialAccount`)**: Store each **Linked Identity** with `provider` (currently `"google"`), immutable `provider_subject` (`sub`), lowercased `email_at_link`, `created_at`, and `last_login_at`, protected by `UniqueConstraint(fields=["provider", "provider_subject"])` and `UniqueConstraint(fields=["user", "provider"])`. Keep `SocialAccount` read-only in Django admin.
- **Operational controls & onboarding parity**:
  - `GOOGLE_OAUTH_ENABLED` acts as a kill-switch (and evaluates false if client ID or secret is missing), hiding the button and blocking `start`, `callback`, and `reauth_deactivate`. `POST /accounts/google/disconnect/` stays available even when OAuth is disabled so linked Students who have set a password can always unlink.
  - Per-IP sliding-window rate limiting (`GOOGLE_OAUTH_IP_LIMIT=20` per `GOOGLE_OAUTH_IP_WINDOW_SECONDS=900`) protects both `start` and `callback` endpoints in `accounts/rate_limiting.py`.
  - Render a local Google `G` SVG (no external CDN) and capture the browser's detected IANA timezone via `static/js/google_oauth.js` (normalized with legacy alias mapping and `UTC` fallback). No interstitial post-signup onboarding screen, and no importing or hotlinking of Google profile pictures.
  - Preserve sanitized `next` URLs through `start` → `callback`, reject disposable email domains on new sign-ups, auto-generate unique URL-safe `User.username` and populate `first_name`/`last_name` on creation (never overwriting existing profile names or timezones on login).
  - Record first-party `FunnelEvent` entries: on new Google sign-ups, record `signup_completed` (`metadata={"has_next": bool(safe_next), "provider": "google"}`) and `email_verified` (`metadata={"provider": "google"}`) while preserving or minting the anonymous `visitor_id` cookie; when an existing `Unverified User` is auto-verified by Google, record `email_verified` (`metadata={"provider": "google"}`, `prefer_signup_visitor=True`).

### 2. Account-Linking and Pre-Account-Takeover Matrix

All `intent=auth` database mutations execute inside `transaction.atomic()` with `select_for_update()` and recover from concurrent `IntegrityError` races without returning HTTP 500. Already-authenticated callers on `intent=auth` redirect to `safe_next` or their dashboard without mutating the session.

| Scenario | Behavior |
| --- | --- |
| Returning `sub` match (`SocialAccount`) | Authenticate strictly by `(provider="google", provider_subject=sub)` (never overwritten or broken by later email changes). Enforce eligibility (active Student, non-staff, non-superuser), update `last_login_at`, leave profile name/timezone untouched, and log in. |
| No `sub` match, `email__iexact` matches active **Verified User** (Student) with no Google link | Silently create `SocialAccount`, preserve existing usable password (user can sign in with either method), and log in. |
| No `sub` match, `email__iexact` matches active **Unverified User** (Student) with no Google link | **Pre-account-takeover guard**: call `set_unusable_password()`, set `is_email_verified=True`, create `SocialAccount`, flush all existing sessions for `user.pk` via `_flush_user_sessions()` **before** `login()`, and record an `email_verified` `FunnelEvent`. |
| Matching email already linked to a different `sub` | Reject cleanly without relinking; prompt the user to sign in with their password or original linked Google account. |
| Matching user (by `sub` or `email`) is inactive, Teacher, staff, or superuser | Reject cleanly via `_google_account_eligibility_error()`. |
| `pending_email__iexact` matches the Google email (on an existing-email match or new sign-up) | Reject cleanly so `Pending Email Change` reservations cannot be bypassed. |
| Gmail dot / `+tag` alias variation matching another account | Do **not** fuzzy-merge accounts; `TrialClaim` canonical hashing (ADR 0013) handles trial anti-abuse separately. |
| New email (no `sub`, `email`, or `pending_email` match) | Reject disposable domains; otherwise create an active Student with `is_email_verified=True`, unusable password, auto-generated username, captured timezone, `SocialAccount`, and `FunnelEvent`s (`signup_completed`, `email_verified`). |
| Explicit `intent=link` from Account Settings | `@student_required` on start and callback; abort if session user changed (`expected_user_id` mismatch); pass `login_hint` only for `gmail.com` / `googlemail.com`; allow linking an external Gmail without mutating `user.email`; reject collisions against another user's `sub`, `email`, or `pending_email`; handle `IntegrityError` via inner savepoint. |
| Explicit `POST /accounts/google/disconnect/` | CSRF-protected `@student_required`; reject if `not user.has_usable_password()` so Google-Only Accounts cannot lock themselves out; delete the `SocialAccount` once a password is set. |

### 3. Google-Only Account Lifecycle

When a Student has a Google **Linked Identity** and `has_usable_password() == False` (a **Google-Only Account**):

- **Set Password (`StyledAccountSetPasswordForm`)**: Account Settings replaces `StyledPasswordChangeForm` with `StyledAccountSetPasswordForm` (no current password prompt and no auto email-verification side effect). Setting a password preserves the current session via `update_session_auth_hash()` and unlocks Google disconnection.
- **Email Change**: Existing `Pending Email Change` verification works unchanged; because returning login looks up `SocialAccount` by immutable `sub`, changing the platform email never breaks Google sign-in.
- **Password Reset Notice (`StyledPasswordResetForm`)**: Django's base reset flow skips unusable-password accounts automatically. For active Google-Only Accounts matching the submitted email (NFKC-casefolded exact match), queue an async Celery informational email (`safe_send_google_only_password_reset_notice_email`, text + HTML) explaining how to sign in with Google, with no reset link. Inactive, deactivated/anonymized, and nonexistent addresses trigger zero emails to preserve non-enumeration.
- **Two-Step Account Deactivation (`intent=reauth_deactivate`)**: Reuse the Google OAuth start/callback pipeline (preferring `social.email_at_link` over `user.email` for `login_hint`), verify `claims["sub"]` against `social.provider_subject` with `hmac.compare_digest`, store a 5-minute user-bound session proof (`google_reauth_deactivate_proof`) without mutating account or database state on `GET`, redirect to `?open_deactivate=1`, and consume the proof inside locked `POST /accounts/settings/deactivate/`. If Google OAuth is disabled, direct the user to set a password first.
- **Atomic Deactivation Cleanup**: `_anonymize_user_and_profile()` deletes the user's `SocialAccount` rows inside the atomic anonymization transaction so the real Google owner can later register a fresh account, while non-reversible `TrialClaim` hashes remain intact.

## Considered Options

- **`django-allauth`**: Rejected because its middleware, URL tree, template overrides, and second authentication backend add significant surface area and conflict with existing custom `User`, email-or-username login, `Pending Email Change`, rate limiting, and `FunnelEvent` logic.
- **Email-only matching for returning Google logins**: Rejected because `Pending Email Change` allows Students to update their platform email address; matching by immutable `sub` prevents login breakage and cross-account hijacking.
- **Preserving passwords when auto-linking an `Unverified User`**: Rejected because an attacker could pre-register a victim's email address with a chosen password and retain access or active sessions after the victim signs in with Google.
- **Fuzzy-merging Gmail dot / `+tag` variants**: Rejected to avoid accidental or malicious account merges; trial anti-abuse is already enforced separately by `TrialClaim` (ADR 0013).

## Consequences

- Verified Students can sign up and return in one click with zero interstitial onboarding, while preserving `ModelBackend` session auth, CSRF protection, `Pending Email Change`, and `TrialClaim` guarantees.
- Host Nginx must issue a canonical `301` redirect from `www` to the apex host (preserving path and query string) before enabling `GOOGLE_OAUTH_ENABLED=True`; otherwise session cookies holding OAuth `state` split across hosts and fail callback validation.
- Requires provisioning a Google Cloud Console OAuth 2.0 Web Application client restricted to `openid`, `email`, and `profile` scopes with exact callback URIs and setting `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, and `GOOGLE_OAUTH_ENABLED` per environment.
- Teacher Sign Up throttling and access control remain separate follow-up work tracked in `BACKLOG.md`.
