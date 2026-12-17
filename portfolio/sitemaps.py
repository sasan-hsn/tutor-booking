from urllib.parse import urlparse

from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .seo import resolve_origin


class StaticViewSitemap(Sitemap):
    """Sitemap covering public, indexable portfolio and marketing routes."""

    changefreq = "weekly"

    def items(self):
        return [
            "portfolio:landing_page",
            "portfolio:availability_preview",
            "portfolio:visual_guide",
            "portfolio:terms_of_service",
            "portfolio:privacy_policy",
        ]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        if item == "portfolio:landing_page":
            return 1.0
        if item in ("portfolio:availability_preview", "portfolio:visual_guide"):
            return 0.8
        return 0.5

    def get_urls(self, page=1, site=None, protocol=None):
        host = site.domain if site is not None else None
        origin = resolve_origin(scheme=protocol, host=host)
        if origin:
            parsed = urlparse(origin)
            return self._urls(page, parsed.scheme, parsed.netloc)
        return super().get_urls(page=page, site=site, protocol=protocol)
