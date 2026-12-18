import re
from dataclasses import dataclass
from urllib.parse import urlparse

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

MAX_CONTACT_CHANNELS = 6

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_HTTPS_VALIDATOR = URLValidator(schemes=["https"])
_PHONE_CHARS_RE = re.compile(r"^[0-9+\-().\s]+$")
_SOCIAL_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.]{1,64}$")
_WA_ME_RE = re.compile(r"^wa\.me/(\d{6,20})/?$", re.IGNORECASE)

CHANNEL_PLATFORM_LABELS = {
    "whatsapp": "WhatsApp",
    "line": "LINE",
    "wechat": "WeChat",
    "zalo": "Zalo",
    "telegram": "Telegram",
    "instagram": "Instagram",
    "kakaotalk": "KakaoTalk",
    "other": "Other",
}

CHANNEL_PLATFORM_PLACEHOLDERS = {
    "whatsapp": "+1 555-123-4567 or https://wa.me/...",
    "line": "LINE ID or https://line.me/ti/p/...",
    "wechat": "WeChat ID (e.g. your_wechat_id)",
    "zalo": "Zalo ID / phone or https://zalo.me/...",
    "telegram": "@username or https://t.me/username",
    "instagram": "@username or https://instagram.com/username",
    "kakaotalk": "KakaoTalk ID or https://open.kakao.com/o/...",
    "other": "Handle/ID or https://...",
}

_SOCIAL_HANDLE_PLATFORMS = {
    "telegram": {
        "canonical_host": "t.me",
        "path_re": re.compile(
            r"^(?:t\.me|telegram\.me)/([A-Za-z0-9_.]{2,64})/?$", re.IGNORECASE
        ),
        "min_len": 2,
        "error": "Enter a valid Telegram @username or https://t.me/ link.",
    },
    "instagram": {
        "canonical_host": "instagram.com",
        "path_re": re.compile(
            r"^(?:www\.)?instagram\.com/([A-Za-z0-9_.]{1,64})/?$", re.IGNORECASE
        ),
        "min_len": 1,
        "error": "Enter a valid Instagram @username or https://instagram.com/ link.",
    },
}


@dataclass(frozen=True)
class ResolvedContactChannel:
    id: int | None
    platform: str
    label: str
    value: str
    is_link: bool
    href: str
    is_copyable: bool
    copy_value: str
    display_value: str


def _has_control_or_html_chars(value: str) -> bool:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return True
    return any(ch in value for ch in ("<", ">", '"', "'"))


def _is_safe_https_url(value: str) -> bool:
    if not value or _has_control_or_html_chars(value):
        return False
    candidate = value.strip()
    if not candidate.lower().startswith("https://"):
        return False
    if any(ch.isspace() for ch in candidate):
        return False
    normalized = "https://" + candidate[8:]
    try:
        _HTTPS_VALIDATOR(normalized)
    except ValidationError:
        return False
    parsed = urlparse(normalized)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _normalize_https_url(value: str) -> str:
    return "https://" + value.strip()[8:]


def normalize_and_validate_channel(
    platform: str,
    value: str,
    custom_label: str = "",
) -> tuple[str, str]:
    """Validate and normalize a ContactChannel (value, custom_label) pair."""
    if platform not in CHANNEL_PLATFORM_LABELS:
        raise ValidationError({"platform": "Select a valid contact platform."})

    raw_val = (value or "").strip()
    raw_label = (custom_label or "").strip()

    if not raw_val:
        raise ValidationError({"value": "Enter a link, phone number, or handle/ID."})

    if _has_control_or_html_chars(raw_val):
        raise ValidationError({"value": "Value contains unsupported characters."})

    if platform == "other":
        if not raw_label:
            raise ValidationError(
                {"custom_label": "Enter a label for an Other contact channel."}
            )
        if _has_control_or_html_chars(raw_label):
            raise ValidationError(
                {"custom_label": "Label contains unsupported characters."}
            )
    else:
        raw_label = ""

    if raw_val.startswith("//"):
        raise ValidationError(
            {"value": "Use a full https:// URL or a plain handle/ID."}
        )

    if _SCHEME_RE.match(raw_val) or "://" in raw_val:
        if not _is_safe_https_url(raw_val):
            raise ValidationError(
                {"value": "Only https:// URLs or plain handles/IDs are allowed."}
            )
        return _normalize_https_url(raw_val), raw_label

    if platform == "whatsapp":
        wa_match = _WA_ME_RE.match(raw_val)
        if wa_match:
            return f"https://wa.me/{wa_match.group(1)}", raw_label
        if not _PHONE_CHARS_RE.match(raw_val):
            raise ValidationError(
                {
                    "value": "Enter a WhatsApp phone number with country code or an https:// URL."
                }
            )
        digits = re.sub(r"\D", "", raw_val)
        if len(digits) < 6 or len(digits) > 20:
            raise ValidationError(
                {
                    "value": "Enter a valid WhatsApp phone number (6–20 digits) or an https:// URL."
                }
            )
        return raw_val, raw_label

    social_spec = _SOCIAL_HANDLE_PLATFORMS.get(platform)
    if social_spec is not None:
        path_match = social_spec["path_re"].match(raw_val)
        if path_match:
            return (
                f"https://{social_spec['canonical_host']}/{path_match.group(1)}",
                raw_label,
            )
        handle = raw_val.lstrip("@").strip()
        if (
            not _SOCIAL_HANDLE_RE.match(handle)
            or len(handle) < social_spec["min_len"]
            or handle.startswith(".")
            or handle.endswith(".")
            or ".." in handle
        ):
            raise ValidationError({"value": social_spec["error"]})
        return handle, raw_label

    return raw_val, raw_label


def resolve_contact_channel(channel) -> ResolvedContactChannel:
    """Resolve a ContactChannel instance into a safe template rendering descriptor."""
    platform = getattr(channel, "platform", "") or ""
    raw_val = (getattr(channel, "value", "") or "").strip()
    label = getattr(channel, "display_label", None) or CHANNEL_PLATFORM_LABELS.get(
        platform, "Contact"
    )

    href = ""
    display_value = raw_val
    is_copyable = False
    copy_value = ""

    if _is_safe_https_url(raw_val):
        href = _normalize_https_url(raw_val)
    elif _SCHEME_RE.match(raw_val) or "://" in raw_val or raw_val.startswith("//"):
        # Unsafe scheme defense-in-depth: never emit href or executable payload
        href = ""
        display_value = ""
    elif platform == "whatsapp":
        wa_match = _WA_ME_RE.match(raw_val)
        if wa_match:
            href = f"https://wa.me/{wa_match.group(1)}"
        else:
            digits = re.sub(r"\D", "", raw_val)
            if len(digits) >= 6:
                href = f"https://wa.me/{digits}"
    elif platform in _SOCIAL_HANDLE_PLATFORMS:
        social_spec = _SOCIAL_HANDLE_PLATFORMS[platform]
        path_match = social_spec["path_re"].match(raw_val)
        if path_match:
            handle = path_match.group(1)
            href = f"https://{social_spec['canonical_host']}/{handle}"
            display_value = f"@{handle}"
        else:
            handle = raw_val.lstrip("@").strip()
            if _SOCIAL_HANDLE_RE.match(handle):
                href = f"https://{social_spec['canonical_host']}/{handle}"
                display_value = f"@{handle}"
    elif raw_val and not _has_control_or_html_chars(raw_val):
        is_copyable = True
        copy_value = raw_val

    return ResolvedContactChannel(
        id=getattr(channel, "id", None),
        platform=platform,
        label=label,
        value=raw_val,
        is_link=bool(href),
        href=href,
        is_copyable=is_copyable,
        copy_value=copy_value,
        display_value=display_value,
    )
