import logging
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.utils import timezone
from django.utils.html import Urlizer, escape

logger = logging.getLogger(__name__)

CHAT_RATE_LIMIT = 30
CHAT_RATE_WINDOW_SECONDS = 60


class SafeChatUrlizer(Urlizer):
    url_template = (
        '<a href="{href}" target="_blank" rel="noopener noreferrer">{url}</a>'
    )

    def is_email_simple(self, value):
        return False

    def handle_word(
        self,
        word,
        *,
        safe_input,
        trim_url_limit=None,
        nofollow=False,
        autoescape=False,
    ):
        lead, middle, trail = self.trim_punctuation(word)
        if not (middle.startswith("http://") or middle.startswith("https://")):
            if autoescape:
                return escape(word)
            return word

        return super().handle_word(
            word,
            safe_input=safe_input,
            trim_url_limit=trim_url_limit,
            nofollow=nofollow,
            autoescape=autoescape,
        )


_chat_urlizer = SafeChatUrlizer()


def format_compact_relative_time(dt, user=None, now=None) -> str:
    """Format a datetime as a compact relative label ('Just now', '5m ago', '3d ago', 'Dec 6')."""
    if dt is None:
        return ""
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except Exception:
            return ""
    if not isinstance(dt, datetime):
        return ""
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())

    ref_now = now or timezone.now()
    if timezone.is_naive(ref_now):
        ref_now = timezone.make_aware(ref_now, timezone.get_current_timezone())

    elapsed = max(0, int((ref_now - dt).total_seconds()))
    if elapsed < 60:
        return "Just now"
    if elapsed < 3600:
        return f"{elapsed // 60}m ago"
    if elapsed < 86400:
        return f"{elapsed // 3600}h ago"
    if elapsed < 7 * 86400:
        return f"{elapsed // 86400}d ago"

    tz_name = getattr(user, "timezone", None) or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    local_dt = timezone.localtime(dt, tz)
    local_now = timezone.localtime(ref_now, tz)
    if local_dt.year == local_now.year:
        return f"{local_dt.strftime('%b')} {local_dt.day}"
    return f"{local_dt.strftime('%b')} {local_dt.day}, {local_dt.year}"


def linkify_message_text(text: str) -> str:
    if not text:
        return ""
    return _chat_urlizer(text, autoescape=True)


def _get_rate_limit_keys(user_id=None, ip: str | None = None) -> list[str]:
    keys = []
    if user_id:
        keys.append(f"rl:chat:user:{user_id}")
    if ip and ip.strip():
        keys.append(f"rl:chat:ip:{ip.strip()}")
    return keys


def check_chat_rate_limit(
    user_id=None,
    ip: str | None = None,
    limit: int = CHAT_RATE_LIMIT,
    window_seconds: int = CHAT_RATE_WINDOW_SECONDS,
) -> tuple[bool, int]:
    try:
        now = time.time()
        keys = _get_rate_limit_keys(user_id=user_id, ip=ip)
        for key in keys:
            timestamps = cache.get(key) or []
            valid_timestamps = [t for t in timestamps if now - t < window_seconds]
            if len(valid_timestamps) >= limit:
                oldest = valid_timestamps[len(valid_timestamps) - limit]
                remaining = max(1, math.ceil(window_seconds - (now - oldest)))
                return False, remaining
        return True, 0
    except Exception as exc:
        logger.warning("Cache failure while checking chat rate limit: %s", exc)
        return True, 0


def record_chat_message(
    user_id=None,
    ip: str | None = None,
    window_seconds: int = CHAT_RATE_WINDOW_SECONDS,
) -> None:
    try:
        now = time.time()
        keys = _get_rate_limit_keys(user_id=user_id, ip=ip)
        for key in keys:
            timestamps = cache.get(key) or []
            valid_timestamps = [t for t in timestamps if now - t < window_seconds]
            valid_timestamps.append(now)
            cache.set(key, valid_timestamps, timeout=window_seconds)
    except Exception as exc:
        logger.warning("Cache failure while recording chat message: %s", exc)
