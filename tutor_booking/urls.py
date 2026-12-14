from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.http import HttpResponse
from django.urls import include, path

from portfolio.seo import robots_txt
from portfolio.sitemaps import StaticViewSitemap

sitemaps = {
    "static": StaticViewSitemap,
}


def health_check(request):
    return HttpResponse("OK", status=200)


urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("portfolio.urls")),
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    path("robots.txt", robots_txt, name="robots_txt"),
    path("accounts/", include("accounts.urls")),
    path("dashboard/finance/", include("payments.urls")),
    path("dashboard/", include("booking.urls")),
    path("wallet/", include("wallet.urls")),
    path("packages/", include("packages.urls")),
    path("messages/", include("chat.urls")),
    path("notifications/", include("notifications.urls")),
    path("health/", health_check, name="health_check"),
]


if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
