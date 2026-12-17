import hashlib
import hmac
import re
import secrets
import unicodedata
from functools import lru_cache
from zoneinfo import available_timezones

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils.http import url_has_allowed_host_and_scheme

_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})

DISPOSABLE_EMAIL_DOMAINS = frozenset(
    {
        "10mail.org",
        "10minemail.com",
        "10minutemail.com",
        "10minutemail.net",
        "33mail.com",
        "anonbox.net",
        "binkmail.com",
        "bobmail.info",
        "burnermail.io",
        "chammy.info",
        "cool.fr.nf",
        "crazymailing.com",
        "devnullmail.com",
        "discard.email",
        "disposablemail.com",
        "dispostable.com",
        "dodgit.com",
        "e4ward.com",
        "emailondeck.com",
        "fakeinbox.com",
        "fakemailgenerator.com",
        "filzmail.com",
        "getairmail.com",
        "getnada.com",
        "grr.la",
        "guerrillamail.biz",
        "guerrillamail.com",
        "guerrillamail.de",
        "guerrillamail.net",
        "guerrillamail.org",
        "guerrillamailblock.com",
        "haltospam.com",
        "harakirimail.com",
        "inboxbear.com",
        "incognitomail.org",
        "jetable.net",
        "jetable.org",
        "kasmail.com",
        "klzlk.com",
        "lhsdv.com",
        "lookugly.com",
        "mailcatch.com",
        "maildrop.cc",
        "mailexpire.com",
        "mailforspam.com",
        "mailimate.com",
        "mailinater.com",
        "mailinator.com",
        "mailinator.net",
        "mailinator.org",
        "mailinator2.com",
        "mailmetrash.com",
        "mailmoat.com",
        "mailnesia.com",
        "mailnull.com",
        "mailsac.com",
        "mailscrap.com",
        "mailshell.com",
        "mailsiphon.com",
        "mailzilla.com",
        "mbx.cc",
        "meltmail.com",
        "mintemail.com",
        "minutemail.com",
        "moakt.com",
        "mohmal.com",
        "msgos.com",
        "mytemp.email",
        "nada.email",
        "nada.ltd",
        "nervmich.net",
        "nospamfor.us",
        "nowmymail.com",
        "objectmail.com",
        "oneoffemail.com",
        "pokemail.net",
        "pookmail.com",
        "proxymail.eu",
        "rcpt.at",
        "recode.me",
        "regbypass.com",
        "rejectmail.com",
        "rppkn.com",
        "safe-mail.net",
        "safetymail.info",
        "sandelf.de",
        "saynotospams.com",
        "selfdestructingmail.com",
        "sharklasers.com",
        "shiftmail.com",
        "shitmail.me",
        "shortmail.net",
        "sibmail.com",
        "slaskpost.se",
        "slopsbox.com",
        "smellfear.com",
        "snakemail.com",
        "sneakemail.com",
        "sogetthis.com",
        "soodonims.com",
        "spam4.me",
        "spamavert.com",
        "spambox.us",
        "spamcannon.com",
        "spamcero.com",
        "spamcon.org",
        "spamcorptastic.com",
        "spamcowboy.com",
        "spamday.com",
        "spamex.com",
        "spamfree24.org",
        "spamgourmet.com",
        "spamhole.com",
        "spaml.com",
        "spammotel.com",
        "spamoff.de",
        "spamslicer.com",
        "spamspot.com",
        "spamthis.co.uk",
        "speed.1s.fr",
        "superrito.com",
        "suremail.info",
        "teewars.org",
        "teleworm.us",
        "temp-mail.de",
        "temp-mail.io",
        "temp-mail.org",
        "tempail.com",
        "tempalias.com",
        "tempe-mail.com",
        "tempemail.biz",
        "tempemail.com",
        "tempinbox.com",
        "tempmail.com",
        "tempmail.de",
        "tempmail.net",
        "tempmailaddress.com",
        "tempmailo.com",
        "thankyou2010.com",
        "thisisnotmyrealemail.com",
        "throwaway.email",
        "throwawaymail.com",
        "tmp-mail.org",
        "tmpmail.net",
        "tmpmail.org",
        "tradermail.info",
        "trash-mail.com",
        "trash2009.com",
        "trashemail.de",
        "trashmail.com",
        "trashmail.me",
        "trashmail.net",
        "trashmail.org",
        "trashymail.com",
        "uggsrock.com",
        "upliftnow.com",
        "uplipht.com",
        "venompen.com",
        "veryrealemail.com",
        "viditag.com",
        "viewcastmedia.com",
        "webm4il.info",
        "wegwerfmail.de",
        "wegwerfmail.net",
        "wegwerfmail.org",
        "wh4f.org",
        "whyspam.me",
        "willselfdestruct.com",
        "winemaven.info",
        "wronghead.com",
        "wuzupmail.net",
        "xagloo.com",
        "yapped.net",
        "yep.it",
        "yogamaven.com",
        "yopmail.com",
        "yopmail.fr",
        "yopmail.net",
        "yuurok.com",
        "zippymail.info",
        "zoemail.org",
    }
)


def is_disposable_email_domain(email: str | None) -> bool:
    """Return True if the email belongs to a known disposable domain (or subdomain)."""
    if not email or not isinstance(email, str):
        return False
    cleaned = email.strip().lower()
    if "@" not in cleaned:
        return False
    _, domain = cleaned.rsplit("@", 1)
    domain = domain.strip(".")
    if not domain:
        return False
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        return True
    parts = domain.split(".")
    return any(
        ".".join(parts[i:]) in DISPOSABLE_EMAIL_DOMAINS
        for i in range(1, len(parts) - 1)
    )


_PLUS_TAG_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "proton.me",
        "protonmail.com",
        "protonmail.ch",
        "pm.me",
        "yahoo.com",
        "ymail.com",
        "rocketmail.com",
        "fastmail.com",
        "fastmail.fm",
        "zoho.com",
        "zohomail.com",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "aol.com",
        "yandex.com",
        "yandex.ru",
        "hey.com",
    }
)


def canonicalize_email(email: str | None) -> str:
    """
    Normalize an email address to its canonical identity:
    - Lowercase and strip surrounding whitespace
    - Normalize googlemail.com -> gmail.com
    - Strip +tag subaddressing suffixes on major providers
    - Remove dots in the local-part for Gmail/Googlemail
    """
    if not email or not isinstance(email, str):
        return ""
    cleaned = email.strip().lower()
    if "@" not in cleaned:
        return ""
    local_part, domain = cleaned.rsplit("@", 1)
    if not local_part or not domain:
        return ""

    if domain in _PLUS_TAG_DOMAINS and "+" in local_part:
        stripped_local = local_part.split("+", 1)[0]
        if stripped_local:
            local_part = stripped_local

    if domain in _GMAIL_DOMAINS:
        domain = "gmail.com"
        dotless_local = local_part.replace(".", "")
        if dotless_local:
            local_part = dotless_local

    return f"{local_part}@{domain}"


def _get_trial_claim_hmac_key() -> bytes:
    configured = (getattr(settings, "TRIAL_CLAIM_HMAC_KEY", "") or "").strip()
    if configured:
        return configured.encode("utf-8")
    secret = (
        getattr(settings, "SECRET_KEY", "") or ""
    ).strip() or "tutor-booking-trial-claim-fallback-v1"
    return hashlib.sha256(f"trial-claim-hmac-v1:{secret}".encode("utf-8")).digest()


ANONYMIZED_EMAIL_DOMAIN = "@anonymized.local"


def is_anonymized_email(email: str | None) -> bool:
    """Return True when the email is blank or uses the GDPR-anonymized placeholder domain."""
    cleaned = (email or "").strip().lower()
    return not cleaned or cleaned.endswith(ANONYMIZED_EMAIL_DOMAIN)


def compute_canonical_email_hash(email: str | None) -> str:
    """Compute a keyed HMAC-SHA256 hex digest for the canonicalized email."""
    canonical = canonicalize_email(email)
    if not canonical:
        return ""
    return hmac.new(
        _get_trial_claim_hmac_key(),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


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
