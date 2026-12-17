import tempfile
import xml.etree.ElementTree as ET
from urllib.robotparser import RobotFileParser

from django.core.files.uploadedfile import SimpleUploadedFile
from django.template import Context, Template
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from packages.models import PackageOffer
from portfolio.models import TeacherProfile


class SitemapTests(TestCase):
    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_sitemap_xml_returns_200_valid_xml_with_only_public_routes(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response["Content-Type"])

        body = response.content.decode("utf-8")
        self.assertNotIn("example.com", body)

        root = ET.fromstring(body)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [el.text for el in root.findall("sm:url/sm:loc", ns)]

        self.assertEqual(
            locs,
            [
                "https://englishwithmary.ir/",
                "https://englishwithmary.ir/book/",
                "https://englishwithmary.ir/guide/",
                "https://englishwithmary.ir/terms/",
                "https://englishwithmary.ir/privacy/",
            ],
        )

        excluded_prefixes = (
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
        for loc in locs:
            for prefix in excluded_prefixes:
                self.assertNotIn(prefix, loc)

    @override_settings(SITE_URL="", ALLOWED_HOSTS=["englishwithmary.ir"])
    def test_sitemap_xml_falls_back_to_request_host_without_example_com(self):
        response = self.client.get(
            "/sitemap.xml",
            HTTP_HOST="englishwithmary.ir",
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        body = response.content.decode("utf-8")
        self.assertNotIn("example.com", body)
        self.assertIn("<loc>https://englishwithmary.ir/</loc>", body)
        self.assertIn("<loc>https://englishwithmary.ir/book/</loc>", body)
        self.assertIn("<loc>https://englishwithmary.ir/guide/</loc>", body)
        self.assertIn("<loc>https://englishwithmary.ir/terms/</loc>", body)
        self.assertIn("<loc>https://englishwithmary.ir/privacy/</loc>", body)


class RobotsTxtTests(TestCase):
    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_robots_txt_returns_plain_text_directives_and_sitemap(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain")

        head_response = self.client.head("/robots.txt")
        self.assertEqual(head_response.status_code, 200)

        body = response.content.decode("utf-8")
        self.assertIn("User-agent: *", body)
        self.assertIn("Allow: /", body)
        self.assertIn("Sitemap: https://englishwithmary.ir/sitemap.xml", body)

        expected_disallows = [
            "/admin/",
            "/accounts/",
            "/dashboard/",
            "/wallet/",
            "/packages/",
            "/messages/",
            "/notifications/",
            "/teacher/",
            "/health/",
        ]
        for path in expected_disallows:
            self.assertIn(f"Disallow: {path}", body)

        rp = RobotFileParser()
        rp.parse(body.splitlines())
        self.assertTrue(rp.can_fetch("*", "https://englishwithmary.ir/"))
        self.assertTrue(rp.can_fetch("*", "https://englishwithmary.ir/guide/"))

        blocked_urls = [
            "https://englishwithmary.ir/admin/",
            "https://englishwithmary.ir/accounts/login/",
            "https://englishwithmary.ir/accounts/signup/",
            "https://englishwithmary.ir/dashboard/student/",
            "https://englishwithmary.ir/dashboard/student/booking/",
            "https://englishwithmary.ir/dashboard/student/book-slot/",
            "https://englishwithmary.ir/dashboard/teacher/",
            "https://englishwithmary.ir/dashboard/finance/",
            "https://englishwithmary.ir/wallet/",
            "https://englishwithmary.ir/packages/my/",
            "https://englishwithmary.ir/messages/",
            "https://englishwithmary.ir/notifications/mark-all-read/",
            "https://englishwithmary.ir/teacher/settings/account/",
            "https://englishwithmary.ir/health/",
        ]
        for url in blocked_urls:
            with self.subTest(url=url):
                self.assertFalse(rp.can_fetch("*", url))

    @override_settings(SITE_URL="", ALLOWED_HOSTS=["englishwithmary.ir"])
    def test_robots_txt_falls_back_to_request_origin(self):
        response = self.client.get(
            "/robots.txt",
            HTTP_HOST="englishwithmary.ir",
            secure=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Sitemap: https://englishwithmary.ir/sitemap.xml",
            response.content.decode("utf-8"),
        )


class PublicSeoMetaTagsTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_landing_page_seo_meta_canonical_og_and_no_noindex(self):
        response = self.client.get(
            f"{reverse('portfolio:landing_page')}?buy_offer=1&utm_source=social"
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-Robots-Tag", response.headers)

        html = response.content.decode("utf-8")
        self.assertNotIn("noindex", html.lower())
        self.assertNotIn("nofollow", html.lower())

        expected_title = (
            f"English with {self.teacher.display_name} — 1-on-1 Online English Tutor"
        )
        self.assertIn(f"<title>{expected_title}</title>", html)
        self.assertIn("1-on-1 online English tutor", html)
        self.assertIn("conversation, IELTS preparation, and business English", html)
        self.assertIn("free 25-minute trial lesson", html)
        self.assertIn(
            '<link rel="canonical" href="https://englishwithmary.ir/">',
            html,
        )
        self.assertIn(
            f'<meta property="og:title" content="{expected_title}">',
            html,
        )
        self.assertIn('<meta property="og:type" content="website">', html)
        self.assertIn(
            '<meta property="og:url" content="https://englishwithmary.ir/">',
            html,
        )
        self.assertIn(
            '<meta property="og:image" content="https://englishwithmary.ir/static/images/hero-piture.png">',
            html,
        )

    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_landing_page_uses_english_with_mary_defaults_when_no_teacher(self):
        PackageOffer.objects.all().delete()
        Tenant.objects.all().delete()
        TeacherProfile.objects.all().delete()

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")

        self.assertIn(
            "<title>English with Mary — 1-on-1 Online English Tutor</title>",
            html,
        )
        self.assertIn(
            '<meta property="og:site_name" content="English with Mary">',
            html,
        )
        self.assertIn(
            '<link rel="canonical" href="https://englishwithmary.ir/">',
            html,
        )

    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_landing_page_uses_teacher_headline_and_hero_image_when_configured(self):
        with tempfile.TemporaryDirectory() as media_tmp:
            with override_settings(MEDIA_ROOT=media_tmp):
                self.teacher.headline = (
                    "Custom IELTS & Business English coaching with Mary."
                )
                self.teacher.hero_image = SimpleUploadedFile(
                    "mary_hero.png",
                    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
                    content_type="image/png",
                )
                self.teacher.save()

                response = self.client.get(reverse("portfolio:landing_page"))
                self.assertEqual(response.status_code, 200)
                html = response.content.decode("utf-8")

                self.assertIn(
                    '<meta name="description" content="Custom IELTS &amp; Business English coaching with Mary.">',
                    html,
                )
                self.assertIn(
                    '<meta property="og:description" content="Custom IELTS &amp; Business English coaching with Mary.">',
                    html,
                )
                self.assertIn(
                    f'<meta property="og:image" content="https://englishwithmary.ir{self.teacher.hero_image.url}">',
                    html,
                )

    @override_settings(SITE_URL="https://englishwithmary.ir")
    def test_guide_page_seo_meta_canonical_og_and_no_noindex(self):
        response = self.client.get(f"{reverse('portfolio:visual_guide')}?ref=footer")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-Robots-Tag", response.headers)

        html = response.content.decode("utf-8")
        self.assertNotIn("noindex", html.lower())
        self.assertNotIn("nofollow", html.lower())

        expected_title = f"Visual Booking &amp; Payment Guide — English with {self.teacher.display_name}"
        self.assertIn(f"<title>{expected_title}</title>", html)
        self.assertIn(
            '<meta name="description" content="Step-by-step visual guide to booking 1-on-1 English lessons',
            html,
        )
        self.assertIn(
            '<link rel="canonical" href="https://englishwithmary.ir/guide/">',
            html,
        )
        self.assertIn(
            f'<meta property="og:title" content="{expected_title}">',
            html,
        )
        self.assertIn('<meta property="og:type" content="website">', html)
        self.assertIn(
            '<meta property="og:url" content="https://englishwithmary.ir/guide/">',
            html,
        )
        self.assertIn(
            '<meta property="og:image" content="https://englishwithmary.ir/', html
        )

    def test_base_template_seo_blocks_are_overridable(self):
        tpl = Template(
            "{% extends 'base.html' %}"
            "{% block title %}Custom Title{% endblock %}"
            "{% block meta_description %}Custom Description{% endblock %}"
            "{% block canonical_url %}https://englishwithmary.ir/custom/{% endblock %}"
            "{% block og_title %}Custom OG Title{% endblock %}"
            "{% block og_description %}Custom OG Description{% endblock %}"
            "{% block og_type %}article{% endblock %}"
            "{% block og_url %}https://englishwithmary.ir/custom/{% endblock %}"
            "{% block og_image %}https://englishwithmary.ir/static/images/custom.png{% endblock %}"
        )
        rendered = tpl.render(
            Context(
                {
                    "canonical_url": "https://englishwithmary.ir/default/",
                    "og_image_url": "https://englishwithmary.ir/static/images/hero-piture.png",
                }
            )
        )
        self.assertIn("<title>Custom Title</title>", rendered)
        self.assertIn(
            '<meta name="description" content="Custom Description">', rendered
        )
        self.assertIn(
            '<link rel="canonical" href="https://englishwithmary.ir/custom/">',
            rendered,
        )
        self.assertIn('<meta property="og:title" content="Custom OG Title">', rendered)
        self.assertIn(
            '<meta property="og:description" content="Custom OG Description">',
            rendered,
        )
        self.assertIn('<meta property="og:type" content="article">', rendered)
        self.assertIn(
            '<meta property="og:url" content="https://englishwithmary.ir/custom/">',
            rendered,
        )
        self.assertIn(
            '<meta property="og:image" content="https://englishwithmary.ir/static/images/custom.png">',
            rendered,
        )


class LegalPagesSEOTests(RoleTestCase):
    """Public /terms/ and /privacy/ pages render editorial HTML with SEO tags."""

    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.contact_email = "mary@example.com"
        self.teacher.save(update_fields=["contact_email"])

    def test_terms_page_renders_200_with_editorial_article_and_anchors(self):
        response = self.client.get(reverse("portfolio:terms_of_service"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("legal-article-card", html)
        self.assertIn("legal-prose", html)
        self.assertIn('id="cancellation-policy"', html)
        self.assertIn('id="refund-policy"', html)
        self.assertIn('id="packages"', html)
        self.assertIn("Terms of Service", html)
        self.assertIn('<link rel="canonical"', html)

    def test_privacy_page_renders_200_with_dynamic_brand_and_contact_email(self):
        response = self.client.get(reverse("portfolio:privacy_policy"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("legal-article-card", html)
        self.assertIn("legal-prose", html)
        self.assertIn("Privacy Policy", html)
        self.assertIn(f"English with {self.teacher.display_name}", html)
        self.assertIn("mary@example.com", html)
        self.assertIn("visitor_id", html)
        self.assertIn("180", html)
        self.assertIn('<link rel="canonical"', html)
