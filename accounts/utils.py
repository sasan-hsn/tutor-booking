import re
import secrets
import unicodedata
from functools import lru_cache
from zoneinfo import available_timezones

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils.http import url_has_allowed_host_and_scheme

TIMEZONE_ALIASES = {
    "Africa/Asmera": "Africa/Asmara",
    "Africa/Timbuktu": "Africa/Bamako",
    "America/Argentina/ComodRivadavia": "America/Argentina/Catamarca",
    "America/Atka": "America/Adak",
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Catamarca": "America/Argentina/Catamarca",
    "America/Coral_Harbour": "America/Atikokan",
    "America/Cordoba": "America/Argentina/Cordoba",
    "America/Ensenada": "America/Tijuana",
    "America/Fort_Wayne": "America/Indiana/Indianapolis",
    "America/Godthab": "America/Nuuk",
    "America/Indianapolis": "America/Indiana/Indianapolis",
    "America/Jujuy": "America/Argentina/Jujuy",
    "America/Knox_IN": "America/Indiana/Knox",
    "America/Louisville": "America/Kentucky/Louisville",
    "America/Mendoza": "America/Argentina/Mendoza",
    "America/Montreal": "America/Toronto",
    "America/Nipigon": "America/Toronto",
    "America/Pangnirtung": "America/Iqaluit",
    "America/Porto_Acre": "America/Rio_Branco",
    "America/Rainy_River": "America/Winnipeg",
    "America/Rosario": "America/Argentina/Cordoba",
    "America/Santa_Isabel": "America/Tijuana",
    "America/Shiprock": "America/Denver",
    "America/Thunder_Bay": "America/Toronto",
    "America/Virgin": "America/Port_of_Spain",
    "America/Yellowknife": "America/Edmonton",
    "Asia/Ashkhabad": "Asia/Ashgabat",
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Chongqing": "Asia/Shanghai",
    "Asia/Chungking": "Asia/Shanghai",
    "Asia/Dacca": "Asia/Dhaka",
    "Asia/Harbin": "Asia/Shanghai",
    "Asia/Istanbul": "Europe/Istanbul",
    "Asia/Kashgar": "Asia/Urumqi",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Macao": "Asia/Macau",
    "Asia/Rangoon": "Asia/Yangon",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Asia/Tel_Aviv": "Asia/Jerusalem",
    "Asia/Thimbu": "Asia/Thimphu",
    "Asia/Ulan_Bator": "Asia/Ulaanbaatar",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "Atlantic/Jan_Mayen": "Arctic/Longyearbyen",
    "Australia/ACT": "Australia/Sydney",
    "Australia/Canberra": "Australia/Sydney",
    "Australia/LHI": "Australia/Lord_Howe",
    "Australia/NSW": "Australia/Sydney",
    "Australia/North": "Australia/Darwin",
    "Australia/Queensland": "Australia/Brisbane",
    "Australia/South": "Australia/Adelaide",
    "Australia/Tasmania": "Australia/Hobart",
    "Australia/Victoria": "Australia/Melbourne",
    "Australia/West": "Australia/Perth",
    "Australia/Yancowinna": "Australia/Broken_Hill",
    "Brazil/Acre": "America/Rio_Branco",
    "Brazil/DeNoronha": "America/Noronha",
    "Brazil/East": "America/Sao_Paulo",
    "Brazil/West": "America/Manaus",
    "Canada/Atlantic": "America/Halifax",
    "Canada/Central": "America/Winnipeg",
    "Canada/Eastern": "America/Toronto",
    "Canada/Mountain": "America/Edmonton",
    "Canada/Newfoundland": "America/St_Johns",
    "Canada/Pacific": "America/Vancouver",
    "Canada/Saskatchewan": "America/Regina",
    "Canada/Yukon": "America/Whitehorse",
    "Chile/Continental": "America/Santiago",
    "Chile/EasterIsland": "Pacific/Easter",
    "Egypt": "Africa/Cairo",
    "Eire": "Europe/Dublin",
    "Etc/GMT": "UTC",
    "Etc/GMT+0": "UTC",
    "Etc/GMT-0": "UTC",
    "Etc/GMT0": "UTC",
    "Etc/Greenwich": "UTC",
    "Etc/UCT": "UTC",
    "Etc/UTC": "UTC",
    "Etc/Universal": "UTC",
    "Etc/Zulu": "UTC",
    "Europe/Belfast": "Europe/London",
    "Europe/Kiev": "Europe/Kyiv",
    "Europe/Nicosia": "Asia/Nicosia",
    "Europe/Tiraspol": "Europe/Chisinau",
    "Europe/Uzhgorod": "Europe/Kyiv",
    "Europe/Zaporozhye": "Europe/Kyiv",
    "GB": "Europe/London",
    "GB-Eire": "Europe/London",
    "GMT": "UTC",
    "GMT+0": "UTC",
    "GMT-0": "UTC",
    "GMT0": "UTC",
    "Greenwich": "UTC",
    "Hongkong": "Asia/Hong_Kong",
    "Iceland": "Atlantic/Reykjavik",
    "Iran": "Asia/Tehran",
    "Israel": "Asia/Jerusalem",
    "Jamaica": "America/Jamaica",
    "Japan": "Asia/Tokyo",
    "Kwajalein": "Pacific/Kwajalein",
    "Libya": "Africa/Tripoli",
    "Mexico/BajaNorte": "America/Tijuana",
    "Mexico/BajaSur": "America/Mazatlan",
    "Mexico/General": "America/Mexico_City",
    "NZ": "Pacific/Auckland",
    "NZ-CHAT": "Pacific/Chatham",
    "Navajo": "America/Denver",
    "PRC": "Asia/Shanghai",
    "Pacific/Enderbury": "Pacific/Kanton",
    "Pacific/Johnston": "Pacific/Honolulu",
    "Pacific/Ponape": "Pacific/Pohnpei",
    "Pacific/Samoa": "Pacific/Pago_Pago",
    "Pacific/Truk": "Pacific/Chuuk",
    "Pacific/Yap": "Pacific/Chuuk",
    "Poland": "Europe/Warsaw",
    "Portugal": "Europe/Lisbon",
    "ROC": "Asia/Taipei",
    "ROK": "Asia/Seoul",
    "Singapore": "Asia/Singapore",
    "Turkey": "Europe/Istanbul",
    "UCT": "UTC",
    "US/Alaska": "America/Anchorage",
    "US/Aleutian": "America/Adak",
    "US/Arizona": "America/Phoenix",
    "US/Central": "America/Chicago",
    "US/East-Indiana": "America/Indiana/Indianapolis",
    "US/Eastern": "America/New_York",
    "US/Hawaii": "Pacific/Honolulu",
    "US/Indiana-Starke": "America/Indiana/Knox",
    "US/Michigan": "America/Detroit",
    "US/Mountain": "America/Denver",
    "US/Pacific": "America/Los_Angeles",
    "US/Samoa": "Pacific/Pago_Pago",
    "Universal": "UTC",
    "W-SU": "Europe/Moscow",
    "Zulu": "UTC",
}


@lru_cache(maxsize=1)
def _get_timezone_lookup() -> dict[str, str]:
    valid = available_timezones()
    lookup = {tz.lower(): tz for tz in valid}
    for alias, target in TIMEZONE_ALIASES.items():
        if target in valid:
            lookup[alias.lower()] = target
    return lookup


def normalize_timezone_name(tz_name: str | None, fallback: str = "UTC") -> str:
    """Resolve legacy IANA aliases and validate against zoneinfo, falling back safely."""
    if not tz_name or not isinstance(tz_name, str):
        return fallback
    cleaned = tz_name.strip()
    if not cleaned:
        return fallback
    valid = available_timezones()
    mapped = TIMEZONE_ALIASES.get(cleaned, cleaned)
    if mapped in valid:
        return mapped
    return _get_timezone_lookup().get(cleaned.lower(), fallback)


def resolve_login_username(identifier: str | None) -> str:
    """Resolve an email login identifier to its internal username cleanly."""
    cleaned = (identifier or "").strip()
    if not cleaned:
        return ""
    if "@" in cleaned:
        User = get_user_model()
        matched_username = (
            User.objects.filter(email__iexact=cleaned)
            .values_list("username", flat=True)
            .first()
        )
        if matched_username:
            return matched_username
    return cleaned


def resolve_login_rate_limit_identifier(raw_identifier: str | None) -> str:
    """Map an email or username login identifier to a canonical lowercase key."""
    cleaned = (raw_identifier or "").strip()
    if not cleaned:
        return ""
    return resolve_login_username(cleaned).lower()


def _slugify_ascii_username_part(value: str) -> str:
    if not value:
        return ""
    ascii_text = (
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    )
    cleaned = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    return cleaned


def generate_unique_student_username(
    first_name: str = "",
    last_name: str = "",
    email: str = "",
    *,
    max_base_length: int = 32,
    fallback: str = "student",
) -> str:
    """Generate a unique, URL-safe internal username from student name or email."""
    name_parts = [
        _slugify_ascii_username_part(part)
        for part in (first_name, last_name)
        if part and part.strip()
    ]
    base = "_".join(part for part in name_parts if part)
    if not base and email:
        local_part = email.split("@", 1)[0]
        base = _slugify_ascii_username_part(local_part)
    if not base:
        base = fallback

    base = base[:max_base_length].rstrip("_") or fallback

    User = get_user_model()
    existing_lower = {
        existing.lower()
        for existing in User.objects.filter(
            Q(username__iexact=base) | Q(username__istartswith=f"{base}_")
        ).values_list("username", flat=True)
    }
    if base.lower() not in existing_lower:
        return base

    for suffix in range(2, 1000):
        candidate = f"{base}_{suffix}"
        if candidate.lower() not in existing_lower:
            return candidate

    while True:
        candidate = f"{base}_{secrets.token_hex(4)}"
        if not User.objects.filter(username__iexact=candidate).exists():
            return candidate


@lru_cache(maxsize=1)
def get_timezone_choices():
    return sorted(available_timezones())


@lru_cache(maxsize=1)
def get_canonical_timezone_choices():
    valid = available_timezones()
    return sorted(
        tz
        for tz in valid
        if tz not in TIMEZONE_ALIASES
        and ("/" in tz or tz == "UTC")
        and not tz.startswith(("Etc/", "SystemV/", "POSIX/", "right/", "posix/"))
    )


def get_safe_redirect_url(request, url: str | None) -> str | None:
    """
    Validate a redirect URL to ensure it is safe to pass to redirect().

    Returns the sanitized URL if valid, or None if invalid or unsafe.

    Security rules:
    - Must be a non-empty string.
    - Must be an absolute path (starts with single '/') or an absolute URL (starts with http:// or https://).
    - Bare relative strings (e.g. 'fvkkuvfk', 'relative/path') are rejected to prevent
      NoReverseMatch crashes in Django's resolve_url() and directory traversal/unexpected relative jumps.
    - Protocol-relative URLs (starts with '//') are rejected to prevent open redirects.
    - Must satisfy url_has_allowed_host_and_scheme against the current request host and scheme.
    """
    if not url or not isinstance(url, str):
        return None

    cleaned_url = url.strip()
    if not cleaned_url:
        return None

    # Reject protocol-relative URLs (e.g. '//evil.com')
    if cleaned_url.startswith("//"):
        return None

    # Must start with a single '/' (site-relative path) or an absolute http(s) URL
    if not (
        cleaned_url.startswith("/") or cleaned_url.startswith(("http://", "https://"))
    ):
        return None

    if not url_has_allowed_host_and_scheme(
        cleaned_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return None

    return cleaned_url
