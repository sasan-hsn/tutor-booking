import json
from decimal import Decimal
from urllib.parse import urljoin, urlparse

from django.conf import settings
from django.http import HttpResponse
from django.templatetags.static import static
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_safe

_JSON_LD_ESCAPES = {
    ord(">"): "\\u003E",
    ord("<"): "\\u003C",
    ord("&"): "\\u0026",
}

DEFAULT_SITE_NAME = "Tutor Booking"
DEFAULT_SEO_TITLE = f"{DEFAULT_SITE_NAME} — 1-on-1 Online English Tutor"
DEFAULT_SEO_DESCRIPTION = (
    f"{DEFAULT_SITE_NAME} — 1-on-1 online English tutor for conversation, "
    "IELTS preparation, and business English. Book a free 25-minute trial lesson."
)


def get_default_site_name() -> str:
    """Return the configured SITE_NAME with a neutral multi-tenant fallback."""
    return (getattr(settings, "SITE_NAME", "") or "").strip() or DEFAULT_SITE_NAME


def get_default_seo_title(site_name: str | None = None) -> str:
    """Return the default SEO title derived from the given brand or settings.SITE_NAME."""
    brand = (site_name or "").strip() or get_default_site_name()
    return f"{brand} — 1-on-1 Online English Tutor"


def get_default_seo_description(site_name: str | None = None) -> str:
    """Return the default SEO meta description derived from the given brand or settings.SITE_NAME."""
    brand = (site_name or "").strip() or get_default_site_name()
    return (
        f"{brand} — 1-on-1 online English tutor for conversation, "
        "IELTS preparation, and business English. Book a free 25-minute trial lesson."
    )


DEFAULT_OG_IMAGE_STATIC_PATH = "images/hero-piture.png"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "testserver"})

ROBOTS_DISALLOW_PATHS = (
    "/admin/",
    "/accounts/",
    "/dashboard/",
    "/wallet/",
    "/packages/",
    "/messages/",
    "/notifications/",
    "/teacher/",
    "/health/",
)


def _extract_hostname(host: str | None) -> str:
    if not host:
        return ""
    return (urlparse(f"//{host}").hostname or "").lower()


def resolve_origin(*, scheme: str | None = None, host: str | None = None) -> str:
    """Resolve the canonical site origin (scheme + netloc) without a trailing slash.

    Prefers non-loopback ``settings.SITE_URL`` (so production always resolves to
    ``https://englishbymary.com`` regardless of proxy/host headers), while honoring
    concrete request hosts in local development and falling back cleanly when
    ``SITE_URL`` is unset.
    """
    site_url = getattr(settings, "SITE_URL", "").strip().rstrip("/")
    parsed = urlparse(site_url) if site_url else None
    configured_origin = (
        f"{parsed.scheme}://{parsed.netloc}"
        if parsed and parsed.scheme and parsed.netloc
        else ""
    )
    configured_hostname = (
        (parsed.hostname or "").lower() if parsed and parsed.hostname else ""
    )

    if configured_origin and configured_hostname not in _LOOPBACK_HOSTS:
        return configured_origin

    request_hostname = _extract_hostname(host)
    if host and request_hostname != "testserver":
        return f"{scheme or 'http'}://{host}"

    if configured_origin:
        return configured_origin

    if host:
        return f"{scheme or 'http'}://{host}"

    return ""


def get_canonical_base_url(request=None) -> str:
    """Return the canonical origin for the given request or configured site."""
    if request is None:
        return resolve_origin()
    return resolve_origin(scheme=request.scheme, host=request.get_host())


def build_canonical_url(request) -> str:
    """Build the clean canonical URL (without query parameters) for the request path."""
    if request is None:
        return ""
    origin = get_canonical_base_url(request)
    if not origin:
        return ""
    path = request.path or "/"
    return f"{origin}{path}"


def build_og_image_url(request, teacher=None) -> str:
    """Build an absolute Open Graph image URL from the teacher hero image or static fallback."""
    if teacher is not None and getattr(teacher, "hero_image", None):
        image_path = teacher.hero_image.url
    else:
        image_path = static(DEFAULT_OG_IMAGE_STATIC_PATH)

    if image_path.startswith(("http://", "https://")):
        return image_path

    origin = get_canonical_base_url(request)
    if not origin:
        return image_path
    return urljoin(f"{origin}/", image_path.lstrip("/"))


def _serialize_json_ld(payload: dict) -> str:
    """Serialize structured data safely for inline <script type="application/ld+json">."""
    raw = json.dumps(payload, ensure_ascii=False).translate(_JSON_LD_ESCAPES)
    return mark_safe(raw)


def build_landing_json_ld(
    request,
    *,
    teacher=None,
    certificates=None,
    description: str = "",
    brand_title: str = "",
) -> str:
    """Build XSS-safe schema.org JSON-LD (@graph: Person + Service) for the landing page."""
    if teacher is None:
        return ""

    origin = get_canonical_base_url(request)
    canonical = build_canonical_url(request)
    image_url = build_og_image_url(request, teacher=teacher)
    display_name = (getattr(teacher, "display_name", "") or "").strip() or (
        brand_title or get_default_site_name()
    )
    resolved_brand = (brand_title or "").strip() or get_default_site_name()
    resolved_description = (description or "").strip() or (
        (getattr(teacher, "headline", "") or "").strip()
        or get_default_seo_description(resolved_brand)
    )

    person = {
        "@type": "Person",
        "name": display_name,
        "jobTitle": "Online English Tutor",
        "knowsLanguage": "English",
        "description": resolved_description,
    }
    if canonical:
        person["@id"] = f"{canonical}#person"
        person["url"] = canonical
    if image_url.startswith(("http://", "https://")):
        person["image"] = image_url

    credentials = []
    for cert in certificates or []:
        title = (getattr(cert, "title", "") or "").strip()
        if not title:
            continue
        cred = {
            "@type": "EducationalOccupationalCredential",
            "name": title,
        }
        issued_by = (getattr(cert, "issued_by", "") or "").strip()
        if issued_by:
            cred["recognizedBy"] = {"@type": "Organization", "name": issued_by}
        cred_url = (getattr(cert, "credential_url", "") or "").strip()
        if cred_url.startswith(("http://", "https://")):
            cred["url"] = cred_url
        credentials.append(cred)
    if credentials:
        person["hasCredential"] = credentials

    booking_url = (
        urljoin(f"{origin}/", reverse("portfolio:availability_preview").lstrip("/"))
        if origin
        else ""
    )

    offers = []
    if getattr(teacher, "offers_trial", False):
        raw_trial = getattr(teacher, "trial_price", None)
        trial_price = raw_trial if raw_trial is not None else Decimal("0.00")
        trial_offer = {
            "@type": "Offer",
            "name": (
                "Free Trial Lesson (25 min)"
                if trial_price == Decimal("0.00")
                else "Trial Lesson (25 min)"
            ),
            "price": f"{trial_price:.2f}",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock",
        }
        if booking_url:
            trial_offer["url"] = booking_url
        offers.append(trial_offer)

    for field_name, label in (
        ("lesson_price_25", "25-Minute 1-on-1 English Lesson"),
        ("lesson_price", "50-Minute 1-on-1 English Lesson"),
    ):
        price = getattr(teacher, field_name, None)
        if price is None:
            continue
        offer = {
            "@type": "Offer",
            "name": label,
            "price": f"{price:.2f}",
            "priceCurrency": "USD",
            "availability": "https://schema.org/InStock",
        }
        if booking_url:
            offer["url"] = booking_url
        offers.append(offer)

    service = {
        "@type": "Service",
        "name": f"{resolved_brand} — 1-on-1 Online English Lessons",
        "serviceType": "Online English Tutoring",
        "provider": (
            {"@id": person["@id"]}
            if "@id" in person
            else {"@type": "Person", "name": display_name}
        ),
        "areaServed": "Worldwide",
        "description": resolved_description,
    }
    if canonical:
        service["@id"] = f"{canonical}#service"
        service["url"] = canonical
    if offers:
        service["offers"] = offers

    return _serialize_json_ld(
        {
            "@context": "https://schema.org",
            "@graph": [person, service],
        }
    )


@require_safe
def robots_txt(request) -> HttpResponse:
    """Serve dynamic robots.txt disallowing private routes and pointing to sitemap.xml."""
    origin = get_canonical_base_url(request)
    sitemap_path = reverse("django.contrib.sitemaps.views.sitemap")
    sitemap_url = (
        urljoin(f"{origin}/", sitemap_path.lstrip("/")) if origin else sitemap_path
    )

    lines = [
        "User-agent: *",
        *[f"Disallow: {path}" for path in ROBOTS_DISALLOW_PATHS],
        "Allow: /",
        "",
        f"Sitemap: {sitemap_url}",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")
