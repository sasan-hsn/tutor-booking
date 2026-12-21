import logging
import math
import threading
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.core.cache.backends.redis import RedisCacheClient

logger = logging.getLogger(__name__)

_LOCAL_CACHE_LOCK = threading.Lock()

_SLIDING_WINDOW_APPEND_LUA = """
local key = KEYS[1]
local cutoff = tonumber(ARGV[1])
local score = tonumber(ARGV[2])
local member = ARGV[3]
local ttl = tonumber(ARGV[4])
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
redis.call('ZADD', key, score, member)
if ttl > 0 then
    redis.call('EXPIRE', key, ttl)
end
return 1
"""


def _get_redis_client_and_key(key: str, *, write: bool = False):
    """Return `(redis_client, namespaced_key)` when the active cache backend is Redis."""
    cache_backend = getattr(cache, "_cache", None)
    if isinstance(cache_backend, RedisCacheClient):
        make_key = getattr(cache, "make_and_validate_key", None) or cache.make_key
        redis_key = make_key(key)
        return cache_backend.get_client(redis_key, write=write), redis_key
    return None, None


def get_client_ip(request) -> str:
    """
    Extract client IP address from reverse proxy headers with anti-spoofing guards.

    SECURITY: Leftmost `X-Forwarded-For` values can be forged by clients if a CDN or
    Nginx proxy appends (rather than overwrites) the header. In production:
    - Overwrite `X-Forwarded-For` / `CF-Connecting-IP` at host Nginx, OR
    - Enable `RATE_LIMIT_TRUST_CF_CONNECTING_IP = True` when origin only accepts
      Cloudflare / Nginx overwrites `CF-Connecting-IP`, OR
    - Set `RATE_LIMIT_TRUSTED_PROXY_COUNT` (e.g., `1` behind host Nginx using
      `$proxy_add_x_forwarded_for`, or `2` behind Cloudflare + host Nginx) so the IP
      is selected right-to-left rather than trusting index `[0]`.

    When neither setting is configured (`None` / `False`), falls back to leftmost
    `X-Forwarded-For` for backward compatibility in local development and tests.
    """
    if getattr(settings, "RATE_LIMIT_TRUST_CF_CONNECTING_IP", False):
        cf_ip = (request.META.get("HTTP_CF_CONNECTING_IP") or "").strip()
        if cf_ip:
            return cf_ip

    x_forwarded_for = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()
    trusted_proxy_count = getattr(settings, "RATE_LIMIT_TRUSTED_PROXY_COUNT", None)

    if trusted_proxy_count is not None:
        proxy_count = int(trusted_proxy_count)
        if proxy_count <= 0 or not x_forwarded_for:
            return remote_addr
        hops = [part.strip() for part in x_forwarded_for.split(",") if part.strip()]
        if not hops:
            return remote_addr
        return hops[-min(len(hops), proxy_count)]

    if x_forwarded_for:
        return x_forwarded_for.split(",")[0].strip()
    return remote_addr


def _get_identifiers(
    user=None, email: str | None = None, ip: str | None = None
) -> list[str]:
    identifiers = []
    if user and getattr(user, "pk", None):
        identifiers.append(f"user:{user.pk}")
    if email and email.strip():
        identifiers.append(f"email:{email.strip().lower()}")
    if ip and ip.strip():
        identifiers.append(f"ip:{ip.strip()}")
    return identifiers


def check_resend_rate_limit(
    user=None,
    email: str | None = None,
    ip: str | None = None,
    cooldown_seconds: int = 60,
    hourly_limit: int = 5,
) -> tuple[bool, str | None, int]:
    """
    Check if a verification resend request is permitted.
    Returns (is_allowed, reason, retry_after_seconds).
    Reasons:
    - 'cooldown': request attempted before cooldown_seconds elapsed.
    - 'ceiling': max requests exceeded in sliding 1-hour window.
    - None: request allowed.
    Fails open if the cache backend is unavailable.
    """
    try:
        now = time.time()
        identifiers = _get_identifiers(user=user, email=email, ip=ip)

        for ident in identifiers:
            # 1. Cooldown check
            if cooldown_seconds > 0:
                cd_key = f"rl:verify_cd:{ident}"
                cd_expiry = cache.get(cd_key)
                if cd_expiry and cd_expiry > now:
                    remaining = max(1, math.ceil(cd_expiry - now))
                    return False, "cooldown", remaining

            # 2. Hourly ceiling check
            hr_key = f"rl:verify_hr:{ident}"
            timestamps = cache.get(hr_key) or []
            valid_timestamps = [t for t in timestamps if now - t < 3600]

            if len(valid_timestamps) >= hourly_limit:
                oldest = valid_timestamps[0]
                remaining = max(1, math.ceil(3600 - (now - oldest)))
                return False, "ceiling", remaining

        return True, None, 0
    except Exception as exc:
        logger.warning("Cache failure while checking resend rate limit: %s", exc)
        return True, None, 0


def record_resend_attempt(
    user=None,
    email: str | None = None,
    ip: str | None = None,
    cooldown_seconds: int = 60,
) -> None:
    """Record a verification resend request to enforce cooldown and hourly sliding ceiling."""
    try:
        now = time.time()
        identifiers = _get_identifiers(user=user, email=email, ip=ip)

        for ident in identifiers:
            if cooldown_seconds > 0:
                cd_key = f"rl:verify_cd:{ident}"
                cache.set(cd_key, now + cooldown_seconds, timeout=cooldown_seconds)

            hr_key = f"rl:verify_hr:{ident}"
            timestamps = cache.get(hr_key) or []
            valid_timestamps = [t for t in timestamps if now - t < 3600]
            valid_timestamps.append(now)
            cache.set(hr_key, valid_timestamps, timeout=3600)
    except Exception as exc:
        logger.warning("Cache failure while recording resend attempt: %s", exc)


LOGIN_COMPOUND_LIMIT = 5
LOGIN_COMPOUND_WINDOW_SECONDS = 300

LOGIN_IP_LIMIT = 20
LOGIN_IP_WINDOW_SECONDS = 900

LOCKOUT_TYPE_COMPOUND = "compound"
LOCKOUT_TYPE_IP_CEILING = "ip_ceiling"


def normalize_username(username: str | None) -> str:
    """Normalize login identifier (email or username) by stripping whitespace and lowercasing."""
    if not username:
        return ""
    return username.strip().lower()


def _get_login_cache_key(ip: str | None, username: str | None) -> str | None:
    norm_user = normalize_username(username)
    if not ip or not ip.strip() or not norm_user:
        return None
    return f"rl:login:user_ip:{ip.strip()}:{norm_user}"


def _get_login_ip_cache_key(ip: str | None) -> str | None:
    if not ip or not ip.strip():
        return None
    return f"rl:login:ip:{ip.strip()}"


def _get_valid_timestamps(key: str, window_seconds: int, now: float) -> list[float]:
    try:
        redis_client, redis_key = _get_redis_client_and_key(key, write=False)
        if redis_client is not None and redis_key is not None:
            cutoff = now - window_seconds
            entries = redis_client.zrangebyscore(
                redis_key,
                f"({repr(cutoff)}",
                "+inf",
                withscores=True,
            )
            timestamps = [float(score) for _, score in entries]
            return sorted(t for t in timestamps if now - t < window_seconds)

        timestamps = cache.get(key) or []
        return [t for t in timestamps if now - t < window_seconds]
    except Exception as exc:
        logger.warning("Cache read failed for key %s: %s", key, exc)
        return []


def _check_window_limit(
    key: str,
    limit: int,
    window_seconds: int,
    now: float,
) -> tuple[bool, int]:
    valid_timestamps = _get_valid_timestamps(key, window_seconds, now)
    if len(valid_timestamps) >= limit:
        idx = len(valid_timestamps) - limit
        oldest = valid_timestamps[idx]
        remaining = max(1, math.ceil(window_seconds - (now - oldest)))
        return False, remaining
    return True, 0


def _append_timestamp(key: str, window_seconds: int, now: float) -> None:
    try:
        redis_client, redis_key = _get_redis_client_and_key(key, write=True)
        if redis_client is not None and redis_key is not None:
            cutoff = now - window_seconds
            ttl = max(1, math.ceil(window_seconds))
            member = f"{now:.6f}:{uuid.uuid4().hex}"
            redis_client.eval(
                _SLIDING_WINDOW_APPEND_LUA,
                1,
                redis_key,
                repr(cutoff),
                repr(now),
                member,
                str(ttl),
            )
            return

        with _LOCAL_CACHE_LOCK:
            timestamps = cache.get(key) or []
            valid_timestamps = [t for t in timestamps if now - t < window_seconds]
            valid_timestamps.append(now)
            cache.set(key, valid_timestamps, timeout=window_seconds)
    except Exception as exc:
        logger.warning("Cache write failed for key %s: %s", key, exc)


def check_login_ip_rate_limit(
    ip: str | None,
    limit: int = LOGIN_IP_LIMIT,
    window_seconds: int = LOGIN_IP_WINDOW_SECONDS,
) -> tuple[bool, int]:
    """Check if a login attempt is permitted for the given client IP under the global IP ceiling."""
    return check_login_rate_limit(
        ip=ip,
        username=None,
        ip_limit=limit,
        ip_window_seconds=window_seconds,
    )


def check_login_rate_limit(
    ip: str | None,
    username: str | None,
    limit: int = LOGIN_COMPOUND_LIMIT,
    window_seconds: int = LOGIN_COMPOUND_WINDOW_SECONDS,
    ip_limit: int = LOGIN_IP_LIMIT,
    ip_window_seconds: int = LOGIN_IP_WINDOW_SECONDS,
) -> tuple[bool, int]:
    """
    Check if a login attempt is permitted for the given (IP, username) pair and global IP ceiling.
    Returns (is_allowed, retry_after_seconds).
    Passive check: Does not write to cache, increment strikes, or extend TTL.
    Fails open if the cache backend is unavailable.
    Emits structured security warning when rate limit is exceeded.
    """
    try:
        now = time.time()
        clean_ip = ip.strip() if ip else ""
        norm_user = normalize_username(username)

        # 1. Global IP ceiling check
        ip_blocked = False
        ip_retry_after = 0
        if clean_ip:
            ip_key = _get_login_ip_cache_key(clean_ip)
            if ip_key:
                allowed, ip_retry_after = _check_window_limit(
                    ip_key, ip_limit, ip_window_seconds, now
                )
                if not allowed:
                    ip_blocked = True

        # 2. Compound (IP, username) check
        compound_blocked = False
        compound_retry_after = 0
        if clean_ip and norm_user:
            compound_key = _get_login_cache_key(clean_ip, norm_user)
            if compound_key:
                allowed, compound_retry_after = _check_window_limit(
                    compound_key, limit, window_seconds, now
                )
                if not allowed:
                    compound_blocked = True

        if ip_blocked or compound_blocked:
            if ip_blocked and compound_blocked:
                lockout_type = LOCKOUT_TYPE_IP_CEILING
                retry_after = max(ip_retry_after, compound_retry_after)
            elif ip_blocked:
                lockout_type = LOCKOUT_TYPE_IP_CEILING
                retry_after = ip_retry_after
            else:
                lockout_type = LOCKOUT_TYPE_COMPOUND
                retry_after = compound_retry_after

            logger.warning(
                "Login rate limit exceeded: ip=%s, username=%s, lockout_type=%s, retry_after=%s",
                clean_ip,
                norm_user,
                lockout_type,
                retry_after,
                extra={
                    "client_ip": clean_ip,
                    "normalized_username": norm_user,
                    "lockout_type": lockout_type,
                    "lockout_reason": lockout_type,
                    "retry_after": retry_after,
                    "retry_duration": retry_after,
                },
            )
            return False, retry_after

        return True, 0
    except Exception as exc:
        logger.warning("Cache failure while checking login rate limit: %s", exc)
        return True, 0


def record_login_failure(
    ip: str | None,
    username: str | None,
    window_seconds: int = LOGIN_COMPOUND_WINDOW_SECONDS,
    ip_window_seconds: int = LOGIN_IP_WINDOW_SECONDS,
) -> None:
    """Record a failed login attempt for the (IP, username) pair and global IP."""
    try:
        now = time.time()
        clean_ip = ip.strip() if ip else ""
        norm_user = normalize_username(username)

        # 1. Record failure in global IP bucket
        if clean_ip:
            ip_key = _get_login_ip_cache_key(clean_ip)
            if ip_key:
                _append_timestamp(ip_key, ip_window_seconds, now)

        # 2. Record failure in compound (IP, username) bucket
        if clean_ip and norm_user:
            compound_key = _get_login_cache_key(clean_ip, norm_user)
            if compound_key:
                _append_timestamp(compound_key, window_seconds, now)
    except Exception as exc:
        logger.warning(
            "Cache failure while recording login failure for ip=%s, username=%s: %s",
            ip,
            username,
            exc,
        )


def reset_login_rate_limit(ip: str | None, username: str | None) -> None:
    """Reset the failed attempts counter for the (IP, username) pair upon successful login."""
    try:
        key = _get_login_cache_key(ip, username)
        if not key:
            return

        cache.delete(key)
    except Exception as exc:
        logger.warning(
            "Cache failure while resetting login rate limit for key %s: %s", key, exc
        )


def reset_login_ip_rate_limit(ip: str | None) -> None:
    """Reset the failed attempts counter for the global client IP."""
    try:
        clean_ip = ip.strip() if ip else ""
        if not clean_ip:
            return
        key = _get_login_ip_cache_key(clean_ip)
        if key:
            cache.delete(key)
    except Exception as exc:
        logger.warning(
            "Cache failure while resetting IP login rate limit for ip %s: %s", ip, exc
        )


SIGNUP_IP_LIMIT = 5
SIGNUP_IP_WINDOW_SECONDS = 3600

TEACHER_SIGNUP_IP_LIMIT = 5
TEACHER_SIGNUP_IP_WINDOW_SECONDS = 3600

TRIAL_BOOKING_IP_LIMIT = 5
TRIAL_BOOKING_IP_WINDOW_SECONDS = 3600

GUEST_INQUIRY_IP_LIMIT = 3
GUEST_INQUIRY_IP_WINDOW_SECONDS = 3600

GOOGLE_OAUTH_IP_LIMIT = 20
GOOGLE_OAUTH_IP_WINDOW_SECONDS = 900


def _check_ip_window_rate_limit(
    prefix: str,
    ip: str | None,
    *,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    try:
        clean_ip = ip.strip() if ip else ""
        if not clean_ip:
            return True, 0
        now = time.time()
        key = f"rl:{prefix}:ip:{clean_ip}"
        allowed, retry_after = _check_window_limit(key, limit, window_seconds, now)
        if not allowed:
            logger.warning(
                "%s rate limit exceeded: ip=%s, retry_after=%s",
                prefix,
                clean_ip,
                retry_after,
            )
        return allowed, retry_after
    except Exception as exc:
        logger.warning("Cache failure while checking %s rate limit: %s", prefix, exc)
        return True, 0


def _record_ip_window_attempt(
    prefix: str,
    ip: str | None,
    *,
    window_seconds: int,
) -> None:
    try:
        clean_ip = ip.strip() if ip else ""
        if not clean_ip:
            return
        now = time.time()
        key = f"rl:{prefix}:ip:{clean_ip}"
        _append_timestamp(key, window_seconds, now)
    except Exception as exc:
        logger.warning("Cache failure while recording %s attempt: %s", prefix, exc)


def check_signup_rate_limit(
    ip: str | None,
    *,
    limit: int | None = None,
    window_seconds: int | None = None,
) -> tuple[bool, int]:
    """Check whether a student signup request is permitted for the given client IP."""
    resolved_limit = (
        limit
        if limit is not None
        else int(getattr(settings, "SIGNUP_IP_LIMIT", SIGNUP_IP_LIMIT))
    )
    resolved_window = (
        window_seconds
        if window_seconds is not None
        else int(
            getattr(settings, "SIGNUP_IP_WINDOW_SECONDS", SIGNUP_IP_WINDOW_SECONDS)
        )
    )
    return _check_ip_window_rate_limit(
        "signup",
        ip,
        limit=resolved_limit,
        window_seconds=resolved_window,
    )


def record_signup_attempt(
    ip: str | None,
    *,
    window_seconds: int | None = None,
) -> None:
    """Record a student signup POST attempt for per-IP sliding-window throttling."""
    resolved_window = (
        window_seconds
        if window_seconds is not None
        else int(
            getattr(settings, "SIGNUP_IP_WINDOW_SECONDS", SIGNUP_IP_WINDOW_SECONDS)
        )
    )
    _record_ip_window_attempt("signup", ip, window_seconds=resolved_window)


def check_teacher_signup_rate_limit(
    ip: str | None,
    *,
    limit: int | None = None,
    window_seconds: int | None = None,
) -> tuple[bool, int]:
    """Check whether a teacher signup attempt is permitted for the given client IP."""
    resolved_limit = _resolve_int_setting(
        limit, "TEACHER_SIGNUP_IP_LIMIT", TEACHER_SIGNUP_IP_LIMIT
    )
    resolved_window = _resolve_int_setting(
        window_seconds,
        "TEACHER_SIGNUP_IP_WINDOW_SECONDS",
        TEACHER_SIGNUP_IP_WINDOW_SECONDS,
    )
    return _check_ip_window_rate_limit(
        "teacher_signup",
        ip,
        limit=resolved_limit,
        window_seconds=resolved_window,
    )


def record_teacher_signup_attempt(
    ip: str | None,
    *,
    window_seconds: int | None = None,
) -> None:
    """Record a teacher signup attempt for per-IP sliding-window throttling."""
    resolved_window = _resolve_int_setting(
        window_seconds,
        "TEACHER_SIGNUP_IP_WINDOW_SECONDS",
        TEACHER_SIGNUP_IP_WINDOW_SECONDS,
    )
    _record_ip_window_attempt("teacher_signup", ip, window_seconds=resolved_window)


def _resolve_int_setting(
    override: int | None,
    setting_name: str,
    default: int,
) -> int:
    """Return an explicit override or coerce the Django setting fallback to int."""
    if override is not None:
        return override
    return int(getattr(settings, setting_name, default))


def check_trial_booking_rate_limit(
    ip: str | None,
    *,
    limit: int | None = None,
    window_seconds: int | None = None,
) -> tuple[bool, int]:
    """Check whether a trial booking request is permitted for the given client IP."""
    resolved_limit = _resolve_int_setting(
        limit, "TRIAL_BOOKING_IP_LIMIT", TRIAL_BOOKING_IP_LIMIT
    )
    resolved_window = _resolve_int_setting(
        window_seconds,
        "TRIAL_BOOKING_IP_WINDOW_SECONDS",
        TRIAL_BOOKING_IP_WINDOW_SECONDS,
    )
    return _check_ip_window_rate_limit(
        "trial_book",
        ip,
        limit=resolved_limit,
        window_seconds=resolved_window,
    )


def record_trial_booking_attempt(
    ip: str | None,
    *,
    window_seconds: int | None = None,
) -> None:
    """Record a trial booking POST attempt for per-IP sliding-window throttling."""
    resolved_window = _resolve_int_setting(
        window_seconds,
        "TRIAL_BOOKING_IP_WINDOW_SECONDS",
        TRIAL_BOOKING_IP_WINDOW_SECONDS,
    )
    _record_ip_window_attempt("trial_book", ip, window_seconds=resolved_window)


def check_guest_inquiry_rate_limit(
    ip: str | None,
    *,
    limit: int | None = None,
    window_seconds: int | None = None,
) -> tuple[bool, int]:
    """Check whether a Quick Contact GuestInquiry submission is permitted for this IP."""
    resolved_limit = _resolve_int_setting(
        limit, "GUEST_INQUIRY_IP_LIMIT", GUEST_INQUIRY_IP_LIMIT
    )
    resolved_window = _resolve_int_setting(
        window_seconds,
        "GUEST_INQUIRY_IP_WINDOW_SECONDS",
        GUEST_INQUIRY_IP_WINDOW_SECONDS,
    )
    return _check_ip_window_rate_limit(
        "guest_inquiry",
        ip,
        limit=resolved_limit,
        window_seconds=resolved_window,
    )


def record_guest_inquiry_attempt(
    ip: str | None,
    *,
    window_seconds: int | None = None,
) -> None:
    """Record a GuestInquiry submission for per-IP sliding-window throttling."""
    resolved_window = _resolve_int_setting(
        window_seconds,
        "GUEST_INQUIRY_IP_WINDOW_SECONDS",
        GUEST_INQUIRY_IP_WINDOW_SECONDS,
    )
    _record_ip_window_attempt("guest_inquiry", ip, window_seconds=resolved_window)


def check_google_oauth_rate_limit(
    ip: str | None,
    *,
    limit: int | None = None,
    window_seconds: int | None = None,
) -> tuple[bool, int]:
    """Check whether a Google OAuth start/callback request is allowed for this IP."""
    resolved_limit = _resolve_int_setting(
        limit, "GOOGLE_OAUTH_IP_LIMIT", GOOGLE_OAUTH_IP_LIMIT
    )
    resolved_window = _resolve_int_setting(
        window_seconds,
        "GOOGLE_OAUTH_IP_WINDOW_SECONDS",
        GOOGLE_OAUTH_IP_WINDOW_SECONDS,
    )
    return _check_ip_window_rate_limit(
        "google_oauth",
        ip,
        limit=resolved_limit,
        window_seconds=resolved_window,
    )


def record_google_oauth_attempt(
    ip: str | None,
    *,
    window_seconds: int | None = None,
) -> None:
    """Record a Google OAuth start/callback request for per-IP sliding-window throttling."""
    resolved_window = _resolve_int_setting(
        window_seconds,
        "GOOGLE_OAUTH_IP_WINDOW_SECONDS",
        GOOGLE_OAUTH_IP_WINDOW_SECONDS,
    )
    _record_ip_window_attempt("google_oauth", ip, window_seconds=resolved_window)
