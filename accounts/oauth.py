import base64
import hashlib
import hmac
import logging
import secrets
import time
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.urls import reverse
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

logger = logging.getLogger(__name__)

GOOGLE_AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_VALID_ISSUERS = frozenset({"accounts.google.com", "https://accounts.google.com"})
GOOGLE_OAUTH_SCOPES = "openid email profile"
GOOGLE_HTTP_TIMEOUT_SECONDS = 10
GOOGLE_CLOCK_SKEW_SECONDS = 10

OAUTH_SESSION_KEY = "google_oauth_pending_states"
MAX_PENDING_OAUTH_STATES = 5
OAUTH_STATE_TTL_SECONDS = 600

DEACTIVATE_REAUTH_SESSION_KEY = "google_reauth_deactivate_proof"
DEACTIVATE_REAUTH_TTL_SECONDS = 300


class GoogleOAuthError(Exception):
    """Typed error raised when Google OAuth token exchange or verification fails."""

    def __init__(self, code: str, user_message: str):
        super().__init__(user_message)
        self.code = code
        self.user_message = user_message


class _TimeoutSession(requests.Session):
    """requests.Session subclass applying a default timeout to every HTTP request."""

    def __init__(self, timeout: float = GOOGLE_HTTP_TIMEOUT_SECONDS):
        super().__init__()
        self._default_timeout = timeout

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", self._default_timeout)
        return super().request(method, url, **kwargs)


def is_google_oauth_enabled() -> bool:
    """Return True only when Google OAuth is enabled and both credentials are set."""
    enabled = bool(getattr(settings, "GOOGLE_OAUTH_ENABLED", False))
    client_id = (getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "") or "").strip()
    client_secret = (getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "") or "").strip()
    return enabled and bool(client_id and client_secret)


def build_google_redirect_uri() -> str:
    """Build the canonical callback URL strictly from settings.SITE_URL."""
    site_url = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    callback_path = reverse("accounts:google_oauth_callback")
    return f"{site_url}{callback_path}"


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a (code_verifier, code_challenge) pair for PKCE S256."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def generate_oauth_state() -> str:
    """Generate a cryptographically random OAuth state token."""
    return secrets.token_urlsafe(32)


def generate_nonce() -> str:
    """Generate a cryptographically random OIDC nonce."""
    return secrets.token_urlsafe(32)


def _prune_pending_states(pending: dict, now: float) -> tuple[dict, bool]:
    """Filter out malformed or expired pending OAuth state entries."""
    cleaned: dict = {}
    pruned = False
    for key, entry in pending.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            pruned = True
            continue
        try:
            created_at = float(entry.get("created_at", 0))
        except (TypeError, ValueError):
            pruned = True
            continue
        if now - created_at >= OAUTH_STATE_TTL_SECONDS:
            pruned = True
            continue
        cleaned[key] = entry
    return cleaned, pruned


def _persist_pending_states(session, pending: dict) -> None:
    """Persist pending OAuth states reliably on Django sessions."""
    if pending:
        session[OAUTH_SESSION_KEY] = pending
    else:
        session.pop(OAUTH_SESSION_KEY, None)
    session.modified = True


def store_pending_oauth_state(
    session,
    *,
    state: str,
    nonce: str,
    code_verifier: str,
    intent: str,
    source: str,
    next_url: str,
    timezone_name: str,
    expected_user_id: int | None = None,
    now: float | None = None,
) -> None:
    """Store a bounded, TTL-scoped pending OAuth state entry in the session."""
    current_ts = time.time() if now is None else float(now)
    raw_pending = session.get(OAUTH_SESSION_KEY)
    pending = dict(raw_pending) if isinstance(raw_pending, dict) else {}
    pending, _ = _prune_pending_states(pending, current_ts)

    pending[state] = {
        "nonce": nonce,
        "code_verifier": code_verifier,
        "intent": intent,
        "source": source,
        "next": next_url or "",
        "timezone": timezone_name or "UTC",
        "expected_user_id": expected_user_id,
        "created_at": current_ts,
    }

    if len(pending) > MAX_PENDING_OAUTH_STATES:
        ordered = sorted(
            pending.items(),
            key=lambda item: float(item[1].get("created_at", 0)),
        )
        pending = dict(ordered[-MAX_PENDING_OAUTH_STATES:])

    _persist_pending_states(session, pending)


def pop_pending_oauth_state(
    session,
    incoming_state: str | None,
    *,
    now: float | None = None,
) -> dict | None:
    """Validate (constant-time) and consume a pending OAuth state entry once."""
    current_ts = time.time() if now is None else float(now)
    raw_pending = session.get(OAUTH_SESSION_KEY)
    if not isinstance(raw_pending, dict):
        return None

    pending, pruned = _prune_pending_states(dict(raw_pending), current_ts)
    matched_key = None
    if isinstance(incoming_state, str) and incoming_state:
        for stored_key in pending.keys():
            if hmac.compare_digest(stored_key, incoming_state):
                matched_key = stored_key
                break

    entry = pending.pop(matched_key) if matched_key is not None else None
    if pruned or matched_key is not None:
        _persist_pending_states(session, pending)

    return entry


def _is_valid_deactivate_reauth_entry(entry, user_id: int, current_ts: float) -> bool:
    if not isinstance(entry, dict):
        return False
    stored_user_id = entry.get("user_id")
    if isinstance(stored_user_id, bool) or stored_user_id != user_id:
        return False
    try:
        verified_at = float(entry.get("verified_at", 0))
    except (TypeError, ValueError):
        return False
    age = current_ts - verified_at
    return 0 <= age < DEACTIVATE_REAUTH_TTL_SECONDS


def store_deactivate_reauth_proof(
    session,
    user_id: int,
    *,
    now: float | None = None,
) -> None:
    """Store a 5-minute Google re-authentication proof bound to user_id."""
    current_ts = time.time() if now is None else float(now)
    session[DEACTIVATE_REAUTH_SESSION_KEY] = {
        "user_id": user_id,
        "verified_at": current_ts,
    }
    session.modified = True


def clear_deactivate_reauth_proof(session) -> None:
    """Remove any stored Google deactivation re-authentication proof."""
    if DEACTIVATE_REAUTH_SESSION_KEY in session:
        session.pop(DEACTIVATE_REAUTH_SESSION_KEY, None)
        session.modified = True


def has_valid_deactivate_reauth_proof(session, user_id: int) -> bool:
    """Return True if a fresh re-auth proof bound to user_id exists; prune invalid ones."""
    entry = session.get(DEACTIVATE_REAUTH_SESSION_KEY)
    if entry is None:
        return False
    if not _is_valid_deactivate_reauth_entry(entry, user_id, time.time()):
        clear_deactivate_reauth_proof(session)
        return False
    return True


def consume_deactivate_reauth_proof(session, user_id: int) -> bool:
    """Consume any stored re-auth proof and return True iff valid for user_id."""
    if DEACTIVATE_REAUTH_SESSION_KEY not in session:
        return False
    entry = session.pop(DEACTIVATE_REAUTH_SESSION_KEY, None)
    session.modified = True
    return _is_valid_deactivate_reauth_entry(entry, user_id, time.time())


def build_google_authorization_url(
    *,
    state: str,
    nonce: str,
    code_challenge: str,
    redirect_uri: str,
    login_hint: str | None = None,
) -> str:
    """Build the Google OIDC authorization URL with PKCE S256 parameters."""
    params = {
        "client_id": (getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "") or "").strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_OAUTH_SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if login_hint and login_hint.strip():
        params["login_hint"] = login_hint.strip()
    return f"{GOOGLE_AUTHORIZATION_ENDPOINT}?{urlencode(params)}"


def exchange_code_for_tokens(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> dict:
    """Exchange a Google authorization code and PKCE verifier for tokens."""
    if not code or not isinstance(code, str):
        raise GoogleOAuthError(
            "missing_code",
            "Google sign-in could not be completed. Please try again.",
        )

    client_id = (getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "") or "").strip()
    client_secret = (getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "") or "").strip()
    payload = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }

    try:
        response = requests.post(
            GOOGLE_TOKEN_ENDPOINT,
            data=payload,
            timeout=GOOGLE_HTTP_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.warning("Google token exchange request failed: %s", exc)
        raise GoogleOAuthError(
            "token_exchange_failed",
            "Could not reach Google to finish signing in. Please try again.",
        ) from exc

    if response.status_code != 200:
        logger.warning(
            "Google token exchange rejected with HTTP %s", response.status_code
        )
        raise GoogleOAuthError(
            "token_exchange_rejected",
            "Google sign-in could not be completed. Please try again.",
        )

    try:
        token_data = response.json()
    except ValueError as exc:
        logger.warning("Google token exchange returned invalid JSON: %s", exc)
        raise GoogleOAuthError(
            "invalid_token_response",
            "Google sign-in could not be completed. Please try again.",
        ) from exc

    raw_id_token = token_data.get("id_token") if isinstance(token_data, dict) else None
    if not isinstance(raw_id_token, str) or not raw_id_token.strip():
        raise GoogleOAuthError(
            "missing_id_token",
            "Google sign-in did not return a valid identity token. Please try again.",
        )
    return token_data


def verify_google_id_token(
    raw_id_token: str,
    *,
    expected_nonce: str,
    client_id: str | None = None,
    transport_request=None,
) -> dict:
    """Verify Google's RS256 ID token signature and strict OIDC claims."""
    if not isinstance(raw_id_token, str) or not raw_id_token.strip():
        raise GoogleOAuthError(
            "missing_id_token",
            "Google sign-in could not be verified. Please try again.",
        )
    if not isinstance(expected_nonce, str) or not expected_nonce:
        raise GoogleOAuthError(
            "missing_nonce",
            "Your sign-in session expired. Please try again.",
        )

    resolved_client_id = (
        client_id
        if client_id is not None
        else (getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "") or "").strip()
    )
    if not resolved_client_id:
        raise GoogleOAuthError(
            "missing_client_id",
            "Google sign-in is temporarily unavailable.",
        )

    session = None
    req = transport_request
    try:
        if req is None:
            session = _TimeoutSession(timeout=GOOGLE_HTTP_TIMEOUT_SECONDS)
            req = google_requests.Request(session=session)
        claims = id_token.verify_oauth2_token(
            raw_id_token,
            req,
            audience=resolved_client_id,
            clock_skew_in_seconds=GOOGLE_CLOCK_SKEW_SECONDS,
        )
    except (GoogleAuthError, requests.RequestException, ValueError) as exc:
        logger.warning("Google ID token verification failed: %s", exc)
        raise GoogleOAuthError(
            "invalid_id_token",
            "Google sign-in could not be verified. Please try again.",
        ) from exc
    finally:
        if session is not None:
            session.close()

    if not isinstance(claims, dict):
        raise GoogleOAuthError(
            "invalid_claims",
            "Google sign-in could not be verified. Please try again.",
        )

    issuer = claims.get("iss")
    if issuer not in GOOGLE_VALID_ISSUERS:
        raise GoogleOAuthError(
            "invalid_issuer",
            "Google sign-in could not be verified. Please try again.",
        )

    if claims.get("aud") != resolved_client_id:
        raise GoogleOAuthError(
            "invalid_audience",
            "Google sign-in could not be verified. Please try again.",
        )

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise GoogleOAuthError(
            "missing_subject",
            "Google sign-in did not include a valid account identifier.",
        )

    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(
        token_nonce, expected_nonce
    ):
        raise GoogleOAuthError(
            "invalid_nonce",
            "Your sign-in session could not be verified. Please try again.",
        )

    if claims.get("email_verified") is not True:
        raise GoogleOAuthError(
            "email_unverified",
            "Your Google email address must be verified before signing in.",
        )

    raw_email = claims.get("email")
    if not isinstance(raw_email, str) or not raw_email.strip():
        raise GoogleOAuthError(
            "missing_email",
            "Google did not share an email address for your account.",
        )

    return {
        "sub": sub.strip(),
        "email": raw_email.strip().lower(),
        "given_name": (claims.get("given_name") or "").strip(),
        "family_name": (claims.get("family_name") or "").strip(),
        "name": (claims.get("name") or "").strip(),
    }
