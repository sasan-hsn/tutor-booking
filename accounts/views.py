import hmac
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.urls.exceptions import NoReverseMatch
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from portfolio.analytics import (
    ensure_visitor_cookie,
    get_visitor_id_from_request,
    prepare_public_csrf_token,
    resolve_or_mint_visitor_id,
    resolve_visitor_id_for_user,
    safe_record_backend_funnel_event,
    set_visitor_cookie,
)
from portfolio.models import FunnelEvent

from .decorators import student_required
from .forms import (
    StudentProfileSettingsForm,
    StudentSignUpForm,
    StyledAccountSetPasswordForm,
    StyledAuthenticationForm,
    StyledPasswordChangeForm,
    TeacherSignUpForm,
)
from .legal import get_default_tenant
from .models import SocialAccount, TermsAcceptance, User
from .oauth import (
    GoogleOAuthError,
    build_google_authorization_url,
    build_google_redirect_uri,
    clear_deactivate_reauth_proof,
    consume_deactivate_reauth_proof,
    exchange_code_for_tokens,
    generate_nonce,
    generate_oauth_state,
    generate_pkce_pair,
    has_valid_deactivate_reauth_proof,
    is_google_oauth_enabled,
    pop_pending_oauth_state,
    store_deactivate_reauth_proof,
    store_pending_oauth_state,
    verify_google_id_token,
)
from .rate_limiting import (
    check_google_oauth_rate_limit,
    check_login_rate_limit,
    check_resend_rate_limit,
    check_signup_rate_limit,
    check_teacher_signup_rate_limit,
    get_client_ip,
    record_google_oauth_attempt,
    record_login_failure,
    record_resend_attempt,
    record_signup_attempt,
    record_teacher_signup_attempt,
    reset_login_rate_limit,
)
from .services import (
    _flush_user_sessions,
    deactivate_and_anonymize_user,
    get_student_deactivation_blockers,
)
from .tasks import (
    safe_send_email_change_confirmation_email,
    safe_send_email_change_emails,
    safe_send_verification_email,
)
from .tokens import (
    email_change_revocation_token_generator,
    email_change_token_generator,
    email_verification_token_generator,
)
from .utils import (
    TIMEZONE_ALIASES,
    generate_unique_student_username,
    get_safe_redirect_url,
    is_disposable_email_domain,
    normalize_timezone_name,
    resolve_login_rate_limit_identifier,
)


def student_signup(request):
    prepare_public_csrf_token(request)
    next_url = request.POST.get("next") or request.GET.get("next")
    safe_next = get_safe_redirect_url(request, next_url)

    if request.method == "POST":
        client_ip = get_client_ip(request)
        is_allowed, retry_after = check_signup_rate_limit(client_ip)
        if not is_allowed:
            form = StudentSignUpForm(
                initial={"timezone": request.POST.get("timezone", "")}
            )
            form.cleaned_data = {}
            minutes = max(1, round(retry_after / 60))
            form.add_error(
                None,
                (
                    f"Too many sign-up attempts from this IP address. Please try again "
                    f"in {minutes} minute{'s' if minutes != 1 else ''}."
                ),
            )
            response = render(
                request,
                "accounts/student_signup.html",
                {
                    "form": form,
                    "next": safe_next or "",
                    "timezone_aliases": TIMEZONE_ALIASES,
                    "google_oauth_enabled": is_google_oauth_enabled(),
                },
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            ensure_visitor_cookie(request, response)
            return response

        record_signup_attempt(client_ip)
        form = StudentSignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            transaction.on_commit(
                lambda: safe_send_verification_email(user.pk, next_url=safe_next)
            )

            visitor_uuid, minted_visitor = resolve_or_mint_visitor_id(request)
            safe_record_backend_funnel_event(
                tenant=get_default_tenant(),
                event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
                visitor_id=visitor_uuid,
                user=user,
                request=request,
                prefer_signup_visitor=False,
                metadata={"has_next": bool(safe_next)},
            )

            response = None
            if safe_next:
                try:
                    response = redirect(safe_next)
                except NoReverseMatch:
                    response = None
            if response is None:
                response = redirect("booking:student_dashboard")
            if minted_visitor is not None:
                set_visitor_cookie(request, response, minted_visitor)
            return response
    else:
        form = StudentSignUpForm()
    response = render(
        request,
        "accounts/student_signup.html",
        {
            "form": form,
            "next": safe_next or "",
            "timezone_aliases": TIMEZONE_ALIASES,
            "google_oauth_enabled": is_google_oauth_enabled(),
        },
    )
    ensure_visitor_cookie(request, response)
    return response


def user_login(request):
    prepare_public_csrf_token(request)
    next_url = request.POST.get("next") or request.GET.get("next")
    safe_next = get_safe_redirect_url(request, next_url)

    if request.method == "POST":
        client_ip = get_client_ip(request)
        raw_username = request.POST.get("username", "")
        rate_limit_identifier = resolve_login_rate_limit_identifier(raw_username)

        is_allowed, retry_after = check_login_rate_limit(
            client_ip, rate_limit_identifier
        )
        if not is_allowed:
            form = StyledAuthenticationForm(
                request, data=request.POST, rate_limited=True
            )
            minutes = max(1, round(retry_after / 60))
            error_msg = (
                f"Too many failed login attempts. Please try again in {minutes} "
                f"minute{'s' if minutes != 1 else ''}."
            )
            form.add_error(None, error_msg)
            response = render(
                request,
                "accounts/login.html",
                {
                    "form": form,
                    "next": safe_next or "",
                    "timezone_aliases": TIMEZONE_ALIASES,
                    "google_oauth_enabled": is_google_oauth_enabled(),
                },
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            ensure_visitor_cookie(request, response)
            return response

        form = StyledAuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            reset_login_rate_limit(client_ip, rate_limit_identifier)
            login(request, user)

            if safe_next:
                try:
                    return redirect(safe_next)
                except NoReverseMatch:
                    pass

            if user.role == User.Role.TEACHER:
                return redirect("booking:teacher_dashboard")
            return redirect("booking:student_dashboard")
        else:
            record_login_failure(client_ip, rate_limit_identifier)
    else:
        form = StyledAuthenticationForm()
    response = render(
        request,
        "accounts/login.html",
        {
            "form": form,
            "next": safe_next or "",
            "timezone_aliases": TIMEZONE_ALIASES,
            "google_oauth_enabled": is_google_oauth_enabled(),
        },
    )
    ensure_visitor_cookie(request, response)
    return response


def _google_origin_redirect_url(source: str, safe_next: str | None) -> str:
    url_name = (
        "accounts:student_signup" if source == "student_signup" else "accounts:login"
    )
    base_url = reverse(url_name)
    if safe_next:
        return f"{base_url}?next={quote(safe_next, safe='')}"
    return base_url


def _redirect_to_safe_next_or_dashboard(request, user, safe_next: str | None):
    if safe_next:
        try:
            return redirect(safe_next)
        except NoReverseMatch:
            pass
    if user.role == User.Role.TEACHER:
        return redirect("booking:teacher_dashboard")
    return redirect("booking:student_dashboard")


_PENDING_EMAIL_CONFLICT_MESSAGE = (
    "This email address is currently reserved by a pending email change. "
    "Please sign in with your password or confirm that change first."
)


def _google_account_eligibility_error(user, *, for_link: bool = False) -> str | None:
    if not user.is_active:
        return "This account is inactive."
    if user.role != User.Role.STUDENT or user.is_staff or user.is_superuser:
        if for_link:
            return "Google account linking is not available for this account."
        return "Please sign in with your password."
    return None


def _get_google_social_account(user) -> SocialAccount | None:
    return SocialAccount.objects.filter(
        user=user,
        provider=SocialAccount.Provider.GOOGLE,
    ).first()


def _check_and_record_google_oauth_rate_limit(request, redirect_url: str):
    client_ip = get_client_ip(request)
    is_allowed, retry_after = check_google_oauth_rate_limit(client_ip)
    if not is_allowed:
        minutes = max(1, round(retry_after / 60))
        messages.warning(
            request,
            (
                f"Too many Google sign-in attempts. Please try again in "
                f"{minutes} minute{'s' if minutes != 1 else ''}."
            ),
        )
        response = redirect(redirect_url)
        response["Retry-After"] = str(retry_after)
        return response
    record_google_oauth_attempt(client_ip)
    return None


def _resolve_google_display_names(claims: dict) -> tuple[str, str]:
    given_name = (claims.get("given_name") or "").strip()
    family_name = (claims.get("family_name") or "").strip()
    full_name = (claims.get("name") or "").strip()
    email_local = claims["email"].split("@", 1)[0].strip()

    if not given_name:
        if full_name:
            parts = full_name.split(None, 1)
            given_name = parts[0]
            if not family_name and len(parts) > 1:
                family_name = parts[1]
        else:
            given_name = email_local or "Student"

    return given_name[:150], family_name[:150]


_GOOGLE_LOGIN_HINT_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def _resolve_google_login_hint(email: str | None) -> str | None:
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return None
    _, domain = cleaned.rsplit("@", 1)
    if domain in _GOOGLE_LOGIN_HINT_DOMAINS:
        return cleaned
    return None


def _render_student_settings(request, **context_kwargs):
    return render(
        request,
        "accounts/profile_settings.html",
        _build_student_settings_context(request, **context_kwargs),
    )


def _start_student_google_oauth_flow(request, *, intent: str, login_hint: str | None):
    settings_url = reverse("accounts:profile_settings")
    rate_limit_response = _check_and_record_google_oauth_rate_limit(
        request, settings_url
    )
    if rate_limit_response is not None:
        return rate_limit_response

    state = generate_oauth_state()
    nonce = generate_nonce()
    code_verifier, code_challenge = generate_pkce_pair()

    store_pending_oauth_state(
        request.session,
        state=state,
        nonce=nonce,
        code_verifier=code_verifier,
        intent=intent,
        source="settings",
        next_url="",
        timezone_name="UTC",
        expected_user_id=request.user.pk,
    )

    redirect_uri = build_google_redirect_uri()
    auth_url = build_google_authorization_url(
        state=state,
        nonce=nonce,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        login_hint=login_hint,
    )
    return redirect(auth_url)


def _exchange_and_verify_google_claims(request, pending: dict) -> dict:
    code = (request.GET.get("code") or "").strip()
    token_data = exchange_code_for_tokens(
        code=code,
        code_verifier=pending.get("code_verifier") or "",
        redirect_uri=build_google_redirect_uri(),
    )
    return verify_google_id_token(
        token_data["id_token"],
        expected_nonce=pending.get("nonce") or "",
    )


@student_required
def _google_oauth_start_link(request):
    settings_url = reverse("accounts:profile_settings")
    if not is_google_oauth_enabled():
        messages.info(request, "Google sign-in is currently unavailable.")
        return redirect(settings_url)

    error_msg = _google_account_eligibility_error(request.user, for_link=True)
    if error_msg:
        messages.error(request, error_msg)
        return redirect(settings_url)

    if _get_google_social_account(request.user) is not None:
        messages.error(
            request, "Your account is already connected to a Google account."
        )
        return redirect(settings_url)

    return _start_student_google_oauth_flow(
        request,
        intent="link",
        login_hint=_resolve_google_login_hint(request.user.email),
    )


@student_required
def _google_oauth_start_reauth_deactivate(request):
    settings_url = reverse("accounts:profile_settings")
    if not is_google_oauth_enabled():
        messages.info(request, "Google sign-in is currently unavailable.")
        return redirect(settings_url)

    error_msg = _google_account_eligibility_error(request.user, for_link=True)
    if error_msg:
        messages.error(request, error_msg)
        return redirect(settings_url)

    social = _get_google_social_account(request.user)
    if social is None:
        messages.error(
            request,
            "Your account does not have a connected Google account to verify with.",
        )
        return redirect(settings_url)

    login_hint = (
        (social.email_at_link or "").strip()
        or (request.user.email or "").strip()
        or None
    )
    return _start_student_google_oauth_flow(
        request,
        intent="reauth_deactivate",
        login_hint=login_hint,
    )


@require_POST
def google_oauth_start(request):
    intent = (request.POST.get("intent") or "auth").strip()
    if intent == "link":
        return _google_oauth_start_link(request)
    if intent == "reauth_deactivate":
        return _google_oauth_start_reauth_deactivate(request)

    raw_source = (request.POST.get("source") or "").strip()
    source = raw_source if raw_source in {"login", "student_signup"} else "login"
    safe_next = get_safe_redirect_url(request, request.POST.get("next"))
    origin_url = _google_origin_redirect_url(source, safe_next)

    if not is_google_oauth_enabled():
        messages.info(request, "Google sign-in is currently unavailable.")
        return redirect(origin_url)

    if intent != "auth":
        messages.error(request, "Unsupported Google sign-in request.")
        return redirect(origin_url)

    if request.user.is_authenticated:
        return _redirect_to_safe_next_or_dashboard(request, request.user, safe_next)

    rate_limit_response = _check_and_record_google_oauth_rate_limit(request, origin_url)
    if rate_limit_response is not None:
        return rate_limit_response

    tz_name = normalize_timezone_name(request.POST.get("timezone"))
    state = generate_oauth_state()
    nonce = generate_nonce()
    code_verifier, code_challenge = generate_pkce_pair()

    store_pending_oauth_state(
        request.session,
        state=state,
        nonce=nonce,
        code_verifier=code_verifier,
        intent=intent,
        source=source,
        next_url=safe_next or "",
        timezone_name=tz_name,
        expected_user_id=None,
    )

    redirect_uri = build_google_redirect_uri()
    auth_url = build_google_authorization_url(
        state=state,
        nonce=nonce,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
    )
    return redirect(auth_url)


@student_required
def _google_oauth_callback_link(request, pending: dict):
    settings_url = reverse("accounts:profile_settings")
    error_msg = _google_account_eligibility_error(request.user, for_link=True)
    if error_msg:
        messages.error(request, error_msg)
        return redirect(settings_url)

    try:
        claims = _exchange_and_verify_google_claims(request, pending)
    except GoogleOAuthError as exc:
        messages.error(request, exc.user_message)
        return redirect(settings_url)

    sub = claims["sub"]
    email = claims["email"]

    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        error_msg = _google_account_eligibility_error(user, for_link=True)
        if error_msg:
            messages.error(request, error_msg)
            return redirect(settings_url)

        if _get_google_social_account(user) is not None:
            messages.error(
                request, "Your account is already connected to a Google account."
            )
            return redirect(settings_url)

        if (
            SocialAccount.objects.filter(
                provider=SocialAccount.Provider.GOOGLE,
                provider_subject=sub,
            )
            .exclude(user=user)
            .exists()
        ):
            messages.error(
                request,
                "This Google account is already linked to another account.",
            )
            return redirect(settings_url)

        if (
            User.objects.filter(Q(email__iexact=email) | Q(pending_email__iexact=email))
            .exclude(pk=user.pk)
            .exists()
        ):
            messages.error(
                request,
                "This Google email address is already associated with another account.",
            )
            return redirect(settings_url)

        try:
            with transaction.atomic():
                SocialAccount.objects.create(
                    user=user,
                    provider=SocialAccount.Provider.GOOGLE,
                    provider_subject=sub,
                    email_at_link=email,
                )
        except IntegrityError:
            messages.error(
                request,
                "We couldn't finish connecting your Google account because another request ran at the same time. Please try again.",
            )
            return redirect(settings_url)

    messages.success(request, "Your Google account has been connected.")
    return redirect(settings_url)


@student_required
def _google_oauth_callback_reauth_deactivate(request, pending: dict):
    settings_url = reverse("accounts:profile_settings")
    error_msg = _google_account_eligibility_error(request.user, for_link=True)
    if error_msg:
        messages.error(request, error_msg)
        return redirect(settings_url)

    try:
        claims = _exchange_and_verify_google_claims(request, pending)
    except GoogleOAuthError as exc:
        messages.error(request, exc.user_message)
        return redirect(settings_url)

    social = _get_google_social_account(request.user)
    if social is None:
        clear_deactivate_reauth_proof(request.session)
        messages.error(
            request,
            "Your account does not have a connected Google account to verify with.",
        )
        return redirect(settings_url)

    if not hmac.compare_digest(claims["sub"], social.provider_subject):
        clear_deactivate_reauth_proof(request.session)
        messages.error(
            request,
            "The Google account you selected does not match the Google account connected to your profile.",
        )
        return redirect(settings_url)

    store_deactivate_reauth_proof(request.session, request.user.pk)
    return redirect(f"{settings_url}?open_deactivate=1")


@require_GET
def google_oauth_callback(request):
    if not is_google_oauth_enabled():
        messages.info(request, "Google sign-in is currently unavailable.")
        return redirect("accounts:login")

    rate_limit_response = _check_and_record_google_oauth_rate_limit(
        request, "accounts:login"
    )
    if rate_limit_response is not None:
        return rate_limit_response

    pending = pop_pending_oauth_state(request.session, request.GET.get("state"))
    if pending is None:
        messages.error(
            request,
            "Your Google sign-in session expired or was invalid. Please try again.",
        )
        return redirect("accounts:login")

    raw_source = pending.get("source") or "login"
    source = (
        raw_source if raw_source in {"login", "student_signup", "settings"} else "login"
    )
    safe_next = get_safe_redirect_url(request, pending.get("next"))
    intent = pending.get("intent") or "auth"
    if intent in {"link", "reauth_deactivate"} or source == "settings":
        origin_url = (
            reverse("accounts:profile_settings")
            if (
                request.user.is_authenticated and request.user.role == User.Role.STUDENT
            )
            else reverse("accounts:login")
        )
    else:
        origin_url = _google_origin_redirect_url(source, safe_next)

    oauth_error = (request.GET.get("error") or "").strip()
    if oauth_error:
        if intent == "link":
            if oauth_error == "access_denied":
                messages.info(request, "Google account linking was cancelled.")
            else:
                messages.error(
                    request,
                    "Google account linking could not be completed. Please try again.",
                )
        elif intent == "reauth_deactivate":
            if oauth_error == "access_denied":
                messages.info(request, "Google verification was cancelled.")
            else:
                messages.error(
                    request,
                    "Google verification could not be completed. Please try again.",
                )
        elif oauth_error == "access_denied":
            messages.info(request, "Google sign-in was cancelled.")
        else:
            messages.error(
                request,
                "Google sign-in could not be completed. Please try again.",
            )
        return redirect(origin_url)

    if intent in {"link", "reauth_deactivate"}:
        expected_user_id = pending.get("expected_user_id")
        if (
            not request.user.is_authenticated
            or expected_user_id is None
            or request.user.pk != expected_user_id
        ):
            action_label = "linking" if intent == "link" else "verification"
            messages.error(
                request,
                f"Your session changed before Google {action_label} completed. Please try again.",
            )
            return redirect(origin_url)
        if intent == "link":
            return _google_oauth_callback_link(request, pending)
        return _google_oauth_callback_reauth_deactivate(request, pending)

    if intent != "auth":
        messages.error(request, "Unsupported Google sign-in request.")
        return redirect(origin_url)

    if request.user.is_authenticated:
        return _redirect_to_safe_next_or_dashboard(request, request.user, safe_next)

    code = (request.GET.get("code") or "").strip()
    redirect_uri = build_google_redirect_uri()
    try:
        token_data = exchange_code_for_tokens(
            code=code,
            code_verifier=pending.get("code_verifier") or "",
            redirect_uri=redirect_uri,
        )
        claims = verify_google_id_token(
            token_data["id_token"],
            expected_nonce=pending.get("nonce") or "",
        )
    except GoogleOAuthError as exc:
        messages.error(request, exc.user_message)
        return redirect(origin_url)

    email = claims["email"]
    sub = claims["sub"]
    tz_name = normalize_timezone_name(pending.get("timezone"))
    newly_verified_existing_user = False

    try:
        with transaction.atomic():
            social = (
                SocialAccount.objects.select_related("user")
                .filter(
                    provider=SocialAccount.Provider.GOOGLE,
                    provider_subject=sub,
                )
                .first()
            )
            if social is not None:
                user = User.objects.select_for_update().get(pk=social.user_id)
                error_msg = _google_account_eligibility_error(user)
                if error_msg:
                    messages.error(request, error_msg)
                    return redirect(origin_url)
                social.last_login_at = timezone.now()
                social.save(update_fields=["last_login_at"])
                created = False
            else:
                existing_user = (
                    User.objects.select_for_update().filter(email__iexact=email).first()
                )
                if existing_user is not None:
                    error_msg = _google_account_eligibility_error(existing_user)
                    if error_msg:
                        messages.error(request, error_msg)
                        return redirect(origin_url)
                    if User.objects.filter(pending_email__iexact=email).exists():
                        messages.error(request, _PENDING_EMAIL_CONFLICT_MESSAGE)
                        return redirect(origin_url)

                    existing_google_link = SocialAccount.objects.filter(
                        user=existing_user,
                        provider=SocialAccount.Provider.GOOGLE,
                    ).first()
                    if existing_google_link is not None:
                        if existing_google_link.provider_subject != sub:
                            messages.error(
                                request,
                                "This account is already linked to a different Google account. Please sign in with your password or use the linked Google account.",
                            )
                            return redirect(origin_url)
                        existing_google_link.last_login_at = timezone.now()
                        existing_google_link.save(update_fields=["last_login_at"])
                    else:
                        if not existing_user.is_email_verified:
                            existing_user.set_unusable_password()
                            existing_user.is_email_verified = True
                            existing_user.save(
                                update_fields=["password", "is_email_verified"]
                            )
                            newly_verified_existing_user = True
                        SocialAccount.objects.create(
                            user=existing_user,
                            provider=SocialAccount.Provider.GOOGLE,
                            provider_subject=sub,
                            email_at_link=email,
                            last_login_at=timezone.now(),
                        )
                    user = existing_user
                    created = False
                elif User.objects.filter(pending_email__iexact=email).exists():
                    messages.error(request, _PENDING_EMAIL_CONFLICT_MESSAGE)
                    return redirect(origin_url)
                else:
                    if is_disposable_email_domain(email):
                        messages.error(
                            request,
                            "Disposable or temporary email addresses are not allowed. Please use a permanent email address.",
                        )
                        return redirect(origin_url)

                    first_name, last_name = _resolve_google_display_names(claims)
                    username = generate_unique_student_username(
                        first_name=first_name,
                        last_name=last_name,
                        email=email,
                    )
                    user = User(
                        username=username,
                        first_name=first_name,
                        last_name=last_name,
                        email=email,
                        role=User.Role.STUDENT,
                        timezone=tz_name,
                        is_email_verified=True,
                    )
                    user.set_unusable_password()
                    user.save()
                    SocialAccount.objects.create(
                        user=user,
                        provider=SocialAccount.Provider.GOOGLE,
                        provider_subject=sub,
                        email_at_link=email,
                        last_login_at=timezone.now(),
                    )
                    created = True
    except IntegrityError:
        messages.error(
            request,
            "We couldn't finish signing you in because another request ran at the same time. Please try again.",
        )
        return redirect(origin_url)

    if newly_verified_existing_user:
        _flush_user_sessions(user.pk)

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")

    minted_visitor = None
    if created:
        visitor_uuid, minted_visitor = resolve_or_mint_visitor_id(request)
        tenant = get_default_tenant()
        safe_record_backend_funnel_event(
            tenant=tenant,
            event_name=FunnelEvent.EventName.SIGNUP_COMPLETED,
            visitor_id=visitor_uuid,
            user=user,
            request=request,
            prefer_signup_visitor=False,
            metadata={"has_next": bool(safe_next), "provider": "google"},
        )
        safe_record_backend_funnel_event(
            tenant=tenant,
            event_name=FunnelEvent.EventName.EMAIL_VERIFIED,
            visitor_id=visitor_uuid,
            user=user,
            request=request,
            prefer_signup_visitor=False,
            metadata={"provider": "google"},
        )
    elif newly_verified_existing_user:
        safe_record_backend_funnel_event(
            tenant=get_default_tenant(),
            event_name=FunnelEvent.EventName.EMAIL_VERIFIED,
            user=user,
            request=request,
            prefer_signup_visitor=True,
            metadata={"provider": "google"},
        )

    response = _redirect_to_safe_next_or_dashboard(request, user, safe_next)
    if minted_visitor is not None:
        set_visitor_cookie(request, response, minted_visitor)
    return response


@student_required
@require_POST
def google_oauth_disconnect(request):
    settings_url = reverse("accounts:profile_settings")
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        social = _get_google_social_account(user)
        if social is None:
            messages.info(request, "Your account is not currently connected to Google.")
            return redirect(settings_url)

        if not user.has_usable_password():
            messages.error(
                request,
                "Set a password before disconnecting Google so you do not lose access to your account.",
            )
            return redirect(settings_url)

        social.delete()

    messages.success(request, "Your Google account has been disconnected.")
    return redirect(settings_url)


@require_POST
def user_logout(request):
    next_url = request.POST.get("next") or request.GET.get("next")
    logout(request)
    safe_next = get_safe_redirect_url(request, next_url)
    if safe_next:
        try:
            return redirect(safe_next)
        except NoReverseMatch:
            pass
    return redirect("/")


def _build_student_settings_context(
    request,
    *,
    form=None,
    password_form=None,
    deactivate_error: str | None = None,
    deactivate_error_is_blocker: bool = False,
    open_deactivate_modal: bool = False,
    open_change_email_modal: bool = False,
) -> dict:
    profile = getattr(request.user, "student_profile", None)
    if form is None:
        form = StudentProfileSettingsForm(profile=profile, user=request.user)
    if password_form is None:
        password_form = (
            StyledPasswordChangeForm(request.user)
            if request.user.has_usable_password()
            else StyledAccountSetPasswordForm(request.user)
        )
    deactivation_blockers = get_student_deactivation_blockers(request.user)
    is_student = request.user.role == User.Role.STUDENT
    google_social_account = (
        _get_google_social_account(request.user) if is_student else None
    )
    google_link_eligibility_error = (
        _google_account_eligibility_error(request.user, for_link=True)
        if is_student
        else None
    )
    has_usable_password = request.user.has_usable_password()
    deactivate_reauth_verified = (
        has_valid_deactivate_reauth_proof(request.session, request.user.pk)
        if is_student and not has_usable_password
        else False
    )
    return {
        "form": form,
        "password_form": password_form,
        "deactivation_blockers": deactivation_blockers,
        "can_deactivate": not deactivation_blockers,
        "google_oauth_enabled": is_google_oauth_enabled(),
        "google_social_account": google_social_account,
        "google_link_eligibility_error": google_link_eligibility_error,
        "has_usable_password": has_usable_password,
        "deactivate_reauth_verified": deactivate_reauth_verified,
        "deactivate_error": deactivate_error,
        "deactivate_error_is_blocker": deactivate_error_is_blocker,
        "open_deactivate_modal": open_deactivate_modal,
        "open_change_email_modal": open_change_email_modal,
    }


@login_required
def profile_settings(request):
    if request.user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")

    profile = getattr(request.user, "student_profile", None)
    open_change_email_modal = False
    open_deactivate_modal = (
        request.method == "GET" and request.GET.get("open_deactivate") == "1"
    )

    if request.method == "POST":
        form = StudentProfileSettingsForm(
            request.POST, request.FILES, profile=profile, user=request.user
        )
        if form.is_valid():
            email_changed = form.save()
            if email_changed:
                transaction.on_commit(
                    lambda: safe_send_email_change_emails(request.user.pk)
                )
                messages.success(
                    request,
                    "Profile updated. A confirmation email has been sent to your new address.",
                )
            else:
                messages.success(request, "Profile updated.")
            return redirect("accounts:profile_settings")
        if form["email"].errors:
            open_change_email_modal = True
    else:
        form = StudentProfileSettingsForm(profile=profile, user=request.user)

    return render(
        request,
        "accounts/profile_settings.html",
        _build_student_settings_context(
            request,
            form=form,
            open_deactivate_modal=open_deactivate_modal,
            open_change_email_modal=open_change_email_modal,
        ),
    )


@login_required
@require_POST
def change_password(request):
    if request.user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")

    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=request.user.pk)
        has_password = locked_user.has_usable_password()
        form_cls = (
            StyledPasswordChangeForm if has_password else StyledAccountSetPasswordForm
        )
        password_form = form_cls(locked_user, request.POST)
        if password_form.is_valid():
            user = password_form.save()
            request.user = user
            update_session_auth_hash(request, user)
            messages.success(
                request,
                "Password updated." if has_password else "Password set.",
            )
            return redirect("accounts:profile_settings")

    request.user = locked_user
    return render(
        request,
        "accounts/profile_settings.html",
        _build_student_settings_context(request, password_form=password_form),
    )


@login_required
@require_POST
def deactivate_account(request):
    if request.user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")

    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=request.user.pk)
        request.user = locked_user

        blockers = get_student_deactivation_blockers(locked_user)
        if blockers:
            return _render_student_settings(
                request,
                deactivate_error=blockers[0]["message"],
                deactivate_error_is_blocker=True,
                open_deactivate_modal=True,
            )

        if locked_user.has_usable_password():
            current_password = request.POST.get("current_password") or ""
            if not current_password or not locked_user.check_password(current_password):
                return _render_student_settings(
                    request,
                    deactivate_error="Incorrect current password.",
                    open_deactivate_modal=True,
                )
        elif not consume_deactivate_reauth_proof(request.session, locked_user.pk):
            has_google = _get_google_social_account(locked_user) is not None
            if has_google and is_google_oauth_enabled():
                deactivate_msg = "Please verify your Google account before deactivating your account."
            elif has_google:
                deactivate_msg = (
                    "Google verification is currently unavailable. Set a password in "
                    "Security settings to deactivate your account."
                )
            else:
                deactivate_msg = "Set a password in Security settings before deactivating your account."
            return _render_student_settings(
                request,
                deactivate_error=deactivate_msg,
                open_deactivate_modal=True,
            )

        try:
            deactivate_and_anonymize_user(locked_user)
        except ValidationError:
            student_blockers = get_student_deactivation_blockers(locked_user)
            fallback_msg = (
                student_blockers[0]["message"]
                if student_blockers
                else "Account cannot be deactivated until remaining balances or active lessons are resolved."
            )
            return _render_student_settings(
                request,
                deactivate_error=fallback_msg,
                deactivate_error_is_blocker=bool(student_blockers),
                open_deactivate_modal=True,
            )

    logout(request)
    messages.info(request, "Your account has been deactivated.")
    return redirect("/")


def confirm_email_change(request, token):
    """
    Handle confirmation link clicks for pending email change:
    - Validate token against pending_email and user password salt.
    - If expired or invalid: render verify_email_invalid.html.
    - If authenticated as different user: render verify_email_conflict.html.
    - If unauthenticated: auto-login user.
    - Atomically: promote pending_email to email, clear pending_email, mark is_email_verified=True.
    - Redirect to profile/account settings with success message.
    """
    user, status = email_change_token_generator.check_token(token)

    if status == "expired":
        return render(
            request,
            "accounts/verify_email_invalid.html",
            {
                "status": "expired",
                "target_user": user,
            },
            status=400,
        )

    if status == "invalid" or not user:
        return render(
            request,
            "accounts/verify_email_invalid.html",
            {
                "status": "invalid",
            },
            status=400,
        )

    # Cross-session conflict protection
    if request.user.is_authenticated and request.user.pk != user.pk:
        return render(
            request,
            "accounts/verify_email_conflict.html",
            {
                "logged_in_user": request.user,
                "target_user": user,
                "token": token,
            },
            status=200,
        )

    # Auto-login if logged out
    if not request.user.is_authenticated:
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")

    # Atomically promote pending_email to email
    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        if not locked_user.pending_email:
            return render(
                request,
                "accounts/verify_email_invalid.html",
                {
                    "status": "invalid",
                },
                status=400,
            )

        # Check for competing claim by another account
        if (
            User.objects.filter(email__iexact=locked_user.pending_email)
            .exclude(pk=locked_user.pk)
            .exists()
        ):
            locked_user.pending_email = None
            locked_user.save(update_fields=["pending_email"])
            messages.error(
                request, "This email address is already claimed by another account."
            )
            if locked_user.role == User.Role.TEACHER:
                return redirect("portfolio:teacher_settings_account")
            return redirect("accounts:profile_settings")

        new_email = locked_user.pending_email
        locked_user.email = new_email
        locked_user.pending_email = None
        locked_user.is_email_verified = True
        locked_user.save(update_fields=["email", "pending_email", "is_email_verified"])

    messages.success(
        request, f"Your email address has been successfully updated to {new_email}."
    )
    if locked_user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")
    return redirect("accounts:profile_settings")


def revoke_email_change(request, token):
    """
    Handle security advisory revocation link:
    - Protected against automated GET pre-fetchers (e.g. Microsoft SafeLinks):
      GET renders confirmation screen without mutating state.
      POST executes cancellation and invalidates token.
    """
    user, status = email_change_revocation_token_generator.check_token(token)

    if status == "expired":
        return render(
            request,
            "accounts/revoke_email_change_invalid.html",
            {
                "status": "expired",
            },
            status=400,
        )

    if status == "invalid" or not user:
        return render(
            request,
            "accounts/revoke_email_change_invalid.html",
            {
                "status": "invalid",
            },
            status=400,
        )

    if request.method == "POST":
        with transaction.atomic():
            locked_user = User.objects.select_for_update().get(pk=user.pk)
            cancelled_email = locked_user.pending_email
            locked_user.pending_email = None
            locked_user.save(update_fields=["pending_email"])

        return render(
            request,
            "accounts/revoke_email_change_success.html",
            {
                "target_user": locked_user,
                "cancelled_email": cancelled_email,
            },
        )

    return render(
        request,
        "accounts/revoke_email_change.html",
        {
            "target_user": user,
            "pending_email": user.pending_email,
            "token": token,
        },
    )


@login_required
@require_POST
def cancel_email_change(request):
    """
    Cancel in-progress email change from profile/account settings.
    Immediately clears user.pending_email, invalidating outstanding tokens.
    """
    if request.user.pending_email:
        request.user.pending_email = None
        request.user.save(update_fields=["pending_email"])
        messages.success(request, "Email change request has been cancelled.")
    else:
        messages.info(request, "No pending email change to cancel.")

    referer = request.META.get("HTTP_REFERER")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}
    ):
        return redirect(referer)
    if request.user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")
    return redirect("accounts:profile_settings")


@login_required
@require_POST
def resend_email_change_email(request):
    """
    Resend confirmation email for pending email change.
    Enforces rate limiting (60s cooldown, 5/hour ceiling).
    """
    if not request.user.pending_email:
        messages.info(request, "No pending email change to resend.")
        if request.user.role == User.Role.TEACHER:
            return redirect("portfolio:teacher_settings_account")
        return redirect("accounts:profile_settings")

    client_ip = get_client_ip(request)
    allowed, reason, retry_after = check_resend_rate_limit(
        user=request.user,
        email=request.user.pending_email,
        ip=client_ip,
    )

    if not allowed:
        if reason == "cooldown":
            msg = f"Please wait {retry_after} second{'s' if retry_after != 1 else ''} before requesting another confirmation email."
        else:
            msg = "Too many confirmation requests. Please try again later."
        messages.warning(request, msg)
    else:
        record_resend_attempt(
            user=request.user,
            email=request.user.pending_email,
            ip=client_ip,
        )
        safe_send_email_change_confirmation_email(request.user.pk)
        messages.success(
            request,
            f"A new confirmation email has been sent to {request.user.pending_email}.",
        )

    referer = request.META.get("HTTP_REFERER")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}
    ):
        return redirect(referer)
    if request.user.role == User.Role.TEACHER:
        return redirect("portfolio:teacher_settings_account")
    return redirect("accounts:profile_settings")


def _is_teacher_signup_allowed(request, invite_code: str) -> bool:
    """Return True when teacher signup is enabled, caller is staff, or invite matches."""
    if getattr(settings, "TEACHER_SIGNUP_ENABLED", False):
        return True
    if request.user.is_authenticated and request.user.is_staff:
        return True
    configured_code = (
        getattr(settings, "TEACHER_SIGNUP_INVITE_CODE", "") or ""
    ).strip()
    if configured_code and invite_code:
        return hmac.compare_digest(
            invite_code.encode("utf-8"),
            configured_code.encode("utf-8"),
        )
    return False


def _render_teacher_signup_closed(request, *, status: int = 403, retry_after: int = 0):
    minutes = max(1, round(retry_after / 60)) if retry_after > 0 else 0
    response = render(
        request,
        "accounts/teacher_signup_closed.html",
        {
            "rate_limited": status == 429,
            "retry_after_minutes": minutes,
        },
        status=status,
    )
    if retry_after > 0:
        response["Retry-After"] = str(retry_after)
    return response


def teacher_signup(request):
    next_url = request.POST.get("next") or request.GET.get("next")
    safe_next = get_safe_redirect_url(request, next_url)

    if request.method == "POST":
        invite_code = (
            request.POST.get("invite_code") or request.GET.get("invite") or ""
        ).strip()
        allowed = _is_teacher_signup_allowed(request, invite_code)
        client_ip = get_client_ip(request)
        is_rate_allowed, retry_after = check_teacher_signup_rate_limit(client_ip)
        if not is_rate_allowed:
            if not allowed:
                return _render_teacher_signup_closed(
                    request, status=429, retry_after=retry_after
                )
            form = TeacherSignUpForm(
                initial={"timezone": request.POST.get("timezone", "")}
            )
            form.cleaned_data = {}
            minutes = max(1, round(retry_after / 60))
            form.add_error(
                None,
                (
                    f"Too many sign-up attempts from this IP address. Please try again "
                    f"in {minutes} minute{'s' if minutes != 1 else ''}."
                ),
            )
            response = render(
                request,
                "accounts/teacher_signup.html",
                {
                    "form": form,
                    "next": safe_next or "",
                    "invite_code": invite_code,
                },
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            return response

        record_teacher_signup_attempt(client_ip)
        if not allowed:
            return _render_teacher_signup_closed(request, status=403)

        form = TeacherSignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            transaction.on_commit(
                lambda: safe_send_verification_email(user.pk, next_url=safe_next)
            )
            if safe_next:
                try:
                    return redirect(safe_next)
                except NoReverseMatch:
                    pass
            return redirect("booking:teacher_dashboard")
    else:
        invite_code = (request.GET.get("invite") or "").strip()
        if not _is_teacher_signup_allowed(request, invite_code):
            if invite_code:
                client_ip = get_client_ip(request)
                is_rate_allowed, retry_after = check_teacher_signup_rate_limit(
                    client_ip
                )
                if not is_rate_allowed:
                    return _render_teacher_signup_closed(
                        request, status=429, retry_after=retry_after
                    )
                record_teacher_signup_attempt(client_ip)
            return _render_teacher_signup_closed(request, status=403)
        form = TeacherSignUpForm()
    return render(
        request,
        "accounts/teacher_signup.html",
        {
            "form": form,
            "next": safe_next or "",
            "invite_code": invite_code,
        },
    )


def verify_email(request, token):
    """
    Handle email verification link clicks:
    - GET: Protected against automated link scanners/prefetchers:
      Renders confirmation screen (or already-verified screen) without mutating state or logging in.
    - POST: Executes verification and auto-login (if logged out), then redirects to safe_next or dashboard.
    - If valid and logged in as different user: display conflict interception screen without mutating session.
    - If expired or invalid: display clear error screen with resend option (HTTP 400).
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    next_url = request.POST.get("next") or request.GET.get("next")
    safe_next = get_safe_redirect_url(request, next_url)

    user, status = email_verification_token_generator.check_token(token)

    if status == "expired":
        return render(
            request,
            "accounts/verify_email_invalid.html",
            {
                "status": "expired",
                "target_user": user,
                "next_url": safe_next,
            },
            status=400,
        )

    if status == "invalid" or not user:
        return render(
            request,
            "accounts/verify_email_invalid.html",
            {
                "status": "invalid",
            },
            status=400,
        )

    # Valid token: cross-session conflict protection
    if request.user.is_authenticated and request.user.pk != user.pk:
        return render(
            request,
            "accounts/verify_email_conflict.html",
            {
                "logged_in_user": request.user,
                "target_user": user,
                "token": token,
                "next_url": safe_next,
            },
            status=200,
        )

    if request.method == "POST":
        # If logged out, auto-login user
        if not request.user.is_authenticated:
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")

        verified_visitor_id = None
        if not user.is_email_verified:
            user.is_email_verified = True
            user.save(update_fields=["is_email_verified"])
            messages.success(request, "Your email has been successfully verified.")
            if user.role == User.Role.STUDENT:
                tenant = get_default_tenant()
                verified_visitor_id = resolve_visitor_id_for_user(
                    tenant=tenant,
                    user=user,
                    request=request,
                    prefer_signup_visitor=True,
                )
                safe_record_backend_funnel_event(
                    tenant=tenant,
                    event_name=FunnelEvent.EventName.EMAIL_VERIFIED,
                    visitor_id=verified_visitor_id,
                    user=user,
                    request=request,
                    prefer_signup_visitor=True,
                )
        else:
            messages.info(request, "Your email is already verified.")

        response = None
        if safe_next:
            try:
                response = redirect(safe_next)
            except NoReverseMatch:
                response = None

        if response is None:
            if user.role == User.Role.TEACHER:
                response = redirect("booking:teacher_dashboard")
            else:
                response = redirect("booking:student_dashboard")

        if (
            verified_visitor_id is not None
            and get_visitor_id_from_request(request) != verified_visitor_id
        ):
            set_visitor_cookie(request, response, verified_visitor_id)
        return response

    # GET request: render confirmation screen without mutating state
    return render(
        request,
        "accounts/verify_email_confirm.html",
        {
            "target_user": user,
            "token": token,
            "next_url": safe_next,
            "is_already_verified": user.is_email_verified,
        },
    )


@require_POST
def resend_verification_email(request):
    """
    Rate-limited endpoint to resend email verification link.
    Enforces a 60-second cooldown and a maximum of 5 requests per hour per user/IP.
    Supports both JSON/AJAX and standard browser form POST.
    """
    client_ip = get_client_ip(request)
    email = request.POST.get("email", "").strip().lower()
    next_url = request.POST.get("next") or request.GET.get("next")
    safe_next = get_safe_redirect_url(request, next_url)

    is_json = (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or "application/json" in request.headers.get("Accept", "")
        or request.content_type == "application/json"
    )

    if request.user.is_authenticated:
        target_user = request.user
    elif email:
        target_user = User.objects.filter(email=email).first()
    else:
        target_user = None

    # Evaluate rate limits
    allowed, reason, retry_after = check_resend_rate_limit(
        user=target_user,
        email=email or (target_user.email if target_user else None),
        ip=client_ip,
    )

    if not allowed:
        if reason == "cooldown":
            msg = f"Please wait {retry_after} second{'s' if retry_after != 1 else ''} before requesting another verification email."
        else:
            msg = "Too many verification requests. Please try again later."

        if is_json:
            return JsonResponse(
                {"error": msg, "reason": reason, "retry_after": retry_after}, status=429
            )
        messages.warning(request, msg)
        referer = request.META.get("HTTP_REFERER")
        if referer and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}
        ):
            return redirect(referer)
        return redirect("accounts:login")

    # If target user exists and already verified
    if target_user and target_user.is_email_verified:
        msg = "Your email address is already verified."
        if is_json:
            return JsonResponse({"message": msg, "already_verified": True}, status=200)
        messages.info(request, msg)
        referer = request.META.get("HTTP_REFERER")
        if referer and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}
        ):
            return redirect(referer)
        if target_user.role == User.Role.TEACHER:
            return redirect("booking:teacher_dashboard")
        return redirect("booking:student_dashboard")

    # Record rate limit attempt
    record_resend_attempt(
        user=target_user,
        email=email or (target_user.email if target_user else None),
        ip=client_ip,
    )

    # Send verification email if user exists and unverified
    if target_user and not target_user.is_email_verified and target_user.email:
        safe_send_verification_email(target_user.pk, next_url=safe_next)

    msg = "A new verification email has been sent. Please check your inbox."
    if is_json:
        return JsonResponse({"status": "ok", "message": msg}, status=200)
    messages.success(request, msg)
    referer = request.META.get("HTTP_REFERER")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}
    ):
        return redirect(referer)
    if request.user.is_authenticated:
        if request.user.role == User.Role.TEACHER:
            return redirect("booking:teacher_dashboard")
        return redirect("booking:student_dashboard")
    return redirect("accounts:login")


@require_GET
def verification_status(request):
    """Return uncached JSON verification state for cross-tab/cross-device polling."""
    if not request.user.is_authenticated:
        response = JsonResponse({"error": "authentication_required"}, status=401)
        response["Cache-Control"] = "no-store"
        return response
    response = JsonResponse({"is_email_verified": bool(request.user.is_email_verified)})
    response["Cache-Control"] = "no-store"
    return response


@student_required
@require_POST
def accept_terms(request):
    """Record student acceptance of the current Terms of Service version."""
    accepted_val = (request.POST.get("accepted") or "").strip().lower()
    if accepted_val not in {"true", "1", "on"}:
        return JsonResponse(
            {
                "error": (
                    "You must accept the Terms of Service and Financial Policy to continue."
                )
            },
            status=400,
        )

    version = settings.TERMS_CURRENT_VERSION
    submitted_version = (request.POST.get("version") or "").strip()
    if submitted_version and submitted_version != version:
        return JsonResponse(
            {
                "error": (
                    "Terms version has been updated. Please refresh and review the latest Terms."
                ),
                "current_version": version,
            },
            status=409,
        )

    tenant = get_default_tenant()
    if tenant is None:
        return JsonResponse({"error": "No active tenant configured."}, status=400)

    ip_address = get_client_ip(request) or "0.0.0.0"
    user_agent = request.META.get("HTTP_USER_AGENT", "")

    try:
        acceptance, _ = TermsAcceptance.objects.get_or_create(
            user=request.user,
            tenant=tenant,
            version=version,
            defaults={
                "ip_address": ip_address,
                "user_agent": user_agent,
            },
        )
    except IntegrityError:
        acceptance = TermsAcceptance.objects.get(
            user=request.user,
            tenant=tenant,
            version=version,
        )

    return JsonResponse(
        {
            "success": True,
            "accepted": True,
            "version": acceptance.version,
            "accepted_at": acceptance.accepted_at.isoformat(),
        }
    )
