from urllib.parse import urljoin, urlparse

from django.conf import settings
from django.http import HttpResponse
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.http import require_safe

DEFAULT_SEO_TITLE = "English with Mary — 1-on-1 Online English Tutor"
DEFAULT_SEO_DESCRIPTION = (
    "English with Mary — 1-on-1 online English tutor for conversation, "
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
    ``https://englishwithmary.ir`` regardless of proxy/host headers), while honoring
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
