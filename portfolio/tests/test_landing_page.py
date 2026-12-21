from decimal import Decimal

from django.urls import reverse

from accounts.models import Tenant
from accounts.tests.base import RoleTestCase
from portfolio.models import TeacherProfile


class LandingPagePricingTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("40.00")
        self.teacher.lesson_price_25 = Decimal("22.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("12.00")
        self.teacher.save()

    def test_landing_page_displays_tiered_pricing(self):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)

        # Check 25-minute lesson pricing and duration
        self.assertContains(response, "22.00")
        self.assertContains(response, "25 min")

        # Check 50-minute lesson pricing and duration
        self.assertContains(response, "40.00")
        self.assertContains(response, "50 min")

        # Check trial session rate
        self.assertContains(response, "12.00")

    def test_landing_page_displays_free_trial_when_trial_price_none(self):
        self.teacher.trial_price = None
        self.teacher.save()

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.content.decode("utf-8").count("First trial session free"),
            1,
        )

    def test_landing_page_hides_trial_when_not_offered(self):
        self.teacher.offers_trial = False
        self.teacher.save()

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Trial session")
        self.assertNotContains(response, "First trial session free")

    def test_landing_page_empty_state_when_no_teacher_profile(self):
        from packages.models import PackageOffer

        PackageOffer.objects.all().delete()
        Tenant.objects.all().delete()
        TeacherProfile.objects.all().delete()
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Teacher Profile Coming Soon")


class StorefrontTabsAndOffersTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("40.00")
        self.teacher.lesson_price_25 = Decimal("22.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("12.00")
        self.teacher.save()
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

    def test_storefront_renders_50m_and_25m_tabs_with_standard_and_public_custom_offers(
        self,
    ):
        from packages.models import PackageOffer

        custom_public = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Spring Intensive 4-Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=4,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("15.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PUBLIC,
            is_active=True,
        )

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        # 50 mins default active tab + 25 mins tab
        self.assertIn('id="ratesTab50"', html)
        self.assertIn('id="ratesTab25"', html)
        self.assertIn('id="ratesPane50"', html)
        self.assertIn('id="ratesPane25"', html)

        # Standard 50m (5x @ 5% off -> $38.00 / lesson, $190.00 total) and 10x @ 10% off -> $36.00 / lesson, $360.00 total
        self.assertIn("5-Lesson Pack (50 min)", html)
        self.assertIn("38.00", html)
        self.assertIn("190.00", html)
        self.assertIn("5% OFF", html)
        self.assertIn("10-Lesson Pack (50 min)", html)
        self.assertIn("36.00", html)
        self.assertIn("360.00", html)
        self.assertIn("10% OFF", html)

        # Standard 25m (10x @ 5% off -> $20.90 / lesson, $209.00 total)
        self.assertIn("10-Lesson Pack (25 min)", html)
        self.assertIn("20.90", html)
        self.assertIn("209.00", html)

        # Public custom offer
        self.assertIn(custom_public.title, html)
        self.assertIn("34.00", html)
        self.assertIn("136.00", html)
        self.assertIn("15% OFF", html)

    def test_private_special_offer_only_visible_to_eligible_logged_in_student(self):
        from django.contrib.auth import get_user_model

        from packages.models import PackageOffer

        User = get_user_model()
        other_student = User.objects.create_user(
            username="other_storefront_student",
            email="other_storefront@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        private_offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="VIP 6-Pack for Student",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=6,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("20.00"),
            validity_days=90,
            visibility=PackageOffer.Visibility.PRIVATE,
            is_active=True,
        )
        private_offer.eligible_students.add(self.student_user)

        # Anonymous user cannot see private offer
        anon_res = self.client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(anon_res, "Special Offer for You")
        self.assertNotContains(anon_res, private_offer.title)

        # Other student cannot see private offer
        self.client.force_login(other_student)
        other_res = self.client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(other_res, "Special Offer for You")
        self.assertNotContains(other_res, private_offer.title)

        # Eligible student sees Special Offer for You
        eligible_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertContains(eligible_res, "Special Offer for You")
        self.assertContains(eligible_res, private_offer.title)
        self.assertContains(eligible_res, f'data-checkout-offer="{private_offer.id}"')

    def test_trial_cta_distinguishes_free_vs_paid_and_ineligible_students(self):
        from datetime import timedelta

        from django.utils import timezone

        from booking.models import Booking

        # Paid trial -> checkout trigger for eligible logged-in student
        paid_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertContains(paid_res, 'data-checkout-single="trial"')

        # Paid trial -> signup redirect preserving buy_single=trial for logged-out visitor
        anon_paid_res = self.client.get(reverse("portfolio:landing_page"))
        self.assertContains(
            anon_paid_res,
            f'{reverse("accounts:student_signup")}?next=/?buy_single=trial',
        )

        # Free trial -> direct link to booking (no checkout trigger)
        self.teacher.trial_price = None
        self.teacher.save()
        free_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(free_res, 'data-checkout-single="trial"')
        self.assertContains(
            free_res, f'{reverse("booking:student_booking")}?lesson_option=trial'
        )

        # Returning student who already took a trial -> Trial CTA hidden
        self.teacher.trial_price = Decimal("12.00")
        self.teacher.save()
        now = timezone.now()
        Booking.objects.create(
            student=self.student_user,
            teacher=self.teacher,
            start_at=now - timedelta(days=2),
            end_at=now - timedelta(days=2) + timedelta(minutes=25),
            lesson_type=Booking.LessonType.TRIAL,
            status=Booking.Status.COMPLETED,
            duration_minutes=25,
            price=Decimal("12.00"),
            held_amount=Decimal("12.00"),
            payment_status=Booking.PaymentStatus.CONSUMED,
        )
        returning_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(returning_res, 'data-checkout-single="trial"')

    def test_logged_out_buy_offer_link_preserves_target_across_login_into_checkout(
        self,
    ):
        from packages.models import PackageOffer

        offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

        anon_res = self.client.get(reverse("portfolio:landing_page"))
        self.assertContains(
            anon_res,
            f'{reverse("accounts:student_signup")}?next=/?buy_offer={offer.id}',
        )

        # Sign up page Log in link preserves ?next=/?buy_offer=<id>
        signup_page = self.client.get(
            f"{reverse('accounts:student_signup')}?next=/?buy_offer={offer.id}"
        )
        self.assertContains(
            signup_page,
            f"{reverse('accounts:login')}?next=%2F%3Fbuy_offer%3D{offer.id}",
        )

        login_res = self.client.post(
            reverse("accounts:login"),
            {
                "username": self.student_user.username,
                "password": "password123",
                "next": f"/?buy_offer={offer.id}",
            },
        )
        self.assertRedirects(
            login_res,
            f"/?buy_offer={offer.id}",
            fetch_redirect_response=False,
        )

        landing_after_login = self.client.get(f"/?buy_offer={offer.id}")
        self.assertEqual(landing_after_login.status_code, 200)
        self.assertContains(landing_after_login, f'data-auto-buy-offer="{offer.id}"')

        # Login page Sign up link also preserves ?next=/?buy_offer=<id>
        login_page = self.client.get(
            f"{reverse('accounts:login')}?next=/?buy_offer={offer.id}"
        )
        self.assertContains(
            login_page,
            f"{reverse('accounts:student_signup')}?next=%2F%3Fbuy_offer%3D{offer.id}",
        )

    def test_storefront_shows_standard_rates_only_when_payments_disabled_or_incomplete(
        self,
    ):
        self.tenant.payments_enabled = False
        self.tenant.save(update_fields=["payments_enabled"])
        res_disabled = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(res_disabled, "5-Lesson Pack (50 min)")
        self.assertNotContains(res_disabled, "data-checkout-offer")

        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        self.teacher.lesson_price_25 = None
        self.teacher.save(update_fields=["lesson_price_25"])
        res_incomplete = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertNotContains(res_incomplete, "5-Lesson Pack (50 min)")
        self.assertNotContains(res_incomplete, "data-checkout-offer")


class LandingPageYouTubeFacadeTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_extract_youtube_id_supports_four_url_patterns_and_non_youtube_fallback(
        self,
    ):
        from portfolio.views import extract_youtube_id

        cases = [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            (
                "https://m.youtube.com/watch?time_continue=5&v=dQw4w9WgXcQ&feature=share",
                "dQw4w9WgXcQ",
            ),
            ("https://youtu.be/dQw4w9WgXcQ?si=abc123", "dQw4w9WgXcQ"),
            ("https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0", "dQw4w9WgXcQ"),
            ("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://player.vimeo.com/video/123456789", None),
            ("", None),
            (None, None),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(extract_youtube_id(url), expected)

    def test_landing_page_renders_youtube_facade_without_eager_iframe(self):
        self.teacher.intro_video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self.teacher.save(update_fields=["intro_video_url"])

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn('data-youtube-id="dQw4w9WgXcQ"', html)
        self.assertIn("https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg", html)
        self.assertIn("https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg", html)
        self.assertNotIn("<iframe", html)

    def test_landing_page_falls_back_to_iframe_for_non_youtube_url(self):
        self.teacher.intro_video_url = "https://player.vimeo.com/video/123456789"
        self.teacher.save(update_fields=["intro_video_url"])

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn('<iframe src="https://player.vimeo.com/video/123456789"', html)
        self.assertNotIn("data-youtube-id=", html)


class LandingPageHeroAndHowItWorksTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.bio = "Line one.\nLine two."
        self.teacher.teaching_philosophy = "Student-first approach."
        self.teacher.save(update_fields=["bio", "teaching_philosophy"])

    def test_hero_ctas_and_prose_classes_and_how_it_works_section(self):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        # Free trial is enabled by default -> Hero CTA says Book Free Trial and routes to Sign Up
        self.assertIn("Book Free Trial", html)
        self.assertIn(
            f'{reverse("accounts:student_signup")}?next={reverse("booking:student_booking")}%3Flesson_option%3Dtrial',
            html,
        )
        self.assertIn('href="#rates"', html)
        self.assertIn("View Lesson Rates", html)
        self.assertIn('class="landing-prose"', html)
        self.assertIn('id="how-it-works"', html)
        self.assertIn("Book Your Lesson", html)
        self.assertIn("Add Funds or Pick a Package", html)
        self.assertIn("Learn 1-on-1 Live", html)
        self.assertIn(f'href="{reverse("portfolio:visual_guide")}"', html)
        self.assertIn('id="howItWorksGuideLink"', html)

    def test_hero_cta_falls_back_to_book_a_lesson_when_trial_disabled_or_paid(self):
        self.teacher.offers_trial = False
        self.teacher.save(update_fields=["offers_trial"])
        no_trial_html = self.client.get(
            reverse("portfolio:landing_page")
        ).content.decode()
        self.assertIn("Book a Lesson", no_trial_html)
        self.assertNotIn("Book Free Trial", no_trial_html)
        self.assertIn(
            f'{reverse("accounts:student_signup")}?next={reverse("booking:student_booking")}',
            no_trial_html,
        )

        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("10.00")
        self.teacher.save(update_fields=["offers_trial", "trial_price"])
        paid_trial_html = self.client.get(
            reverse("portfolio:landing_page")
        ).content.decode()
        self.assertIn("Book a Lesson", paid_trial_html)
        self.assertNotIn("Book Free Trial", paid_trial_html)

    def test_teacher_hero_cta_still_links_to_dashboard(self):
        response = self.teacher_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Go to Dashboard")

    def test_hero_defines_max_w_5xl_and_single_row_cta_group_markup(self):
        from pathlib import Path

        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static" / "css" / "style.css").read_text(
            encoding="utf-8"
        )
        self.assertIn(".max-w-5xl", css)
        self.assertIn(".hero-cta-group", css)

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn("hero-cta-group", html)


class LandingPageTestimonialsTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_testimonials_section_and_nav_link_omitted_when_zero_approved_reviews(self):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertNotIn('id="testimonials"', html)
        self.assertNotIn("No reviews yet.", html)
        self.assertNotIn("#testimonials", html)

    def test_testimonials_renders_capitalized_names_and_equal_height_cards_when_reviews_exist(
        self,
    ):
        from datetime import timedelta

        from django.utils import timezone

        from booking.models import Booking, Review

        now = timezone.now()
        booking = Booking.objects.create(
            teacher=self.teacher,
            student=self.student_user,
            start_at=now - timedelta(hours=2),
            end_at=now - timedelta(hours=1),
            status=Booking.Status.COMPLETED,
        )
        Review.objects.create(
            student=self.student_user,
            booking=booking,
            rating=5,
            comment="Great lesson!",
            is_approved=True,
        )

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn('id="testimonials"', html)
        self.assertIn("#testimonials", html)
        self.assertIn("text-capitalize", html)
        self.assertIn("testimonial-card d-flex flex-column", html)
        self.assertIn("flex-grow-1", html)


class LandingPageRatesPolishTests(RoleTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

    def setUp(self):
        super().setUp()
        self.teacher.lesson_price = Decimal("40.00")
        self.teacher.lesson_price_25 = Decimal("22.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("2.00")
        self.teacher.save()
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

    def test_teacher_preview_standardizes_all_rate_cards_to_disabled_teacher_preview(
        self,
    ):
        response = self.teacher_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        # Trial + 1 Lesson (50m & 25m) + 10-pack/5-pack (50m & 25m) -> all use disabled Teacher Preview
        self.assertGreaterEqual(html.count("Teacher Preview"), 5)
        self.assertNotIn("Go to Dashboard</a>", html)
        # Hero still has Go to Dashboard, but rate cards should not have active storefront-checkout-btn
        self.assertNotIn("storefront-checkout-btn", html)

    def test_best_value_package_has_featured_anchor_and_reassurance_line_renders(self):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn("card-offer-featured", html)
        self.assertIn("Best Value", html)
        self.assertIn("rate-reassurance-note", html)
        self.assertIn("trial-cta-actions", html)
        self.assertIn("trial-cta-btn", html)


class LandingPageVideoAspectAndPlatformTests(RoleTestCase):
    """Landing page portrait 9:16 intro video and Step 3 meeting platform labels."""

    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile

    def test_is_youtube_shorts_url_detects_shorts_hosts_and_rejects_spoofs(self):
        from portfolio.views import is_youtube_shorts_url

        self.assertTrue(
            is_youtube_shorts_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")
        )
        self.assertTrue(
            is_youtube_shorts_url(
                "https://youtube.com/shorts/dQw4w9WgXcQ?feature=share"
            )
        )
        self.assertTrue(
            is_youtube_shorts_url("https://m.youtube.com/shorts/dQw4w9WgXcQ")
        )
        self.assertFalse(
            is_youtube_shorts_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        )
        self.assertFalse(
            is_youtube_shorts_url("https://evil.com/youtube.com/shorts/dQw4w9WgXcQ")
        )
        self.assertFalse(is_youtube_shorts_url(""))

    def test_shorts_url_with_auto_aspect_renders_portrait_video_wrapper(self):
        self.teacher.intro_video_url = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.teacher.intro_video_aspect = self.teacher.VideoAspect.AUTO
        self.teacher.save(update_fields=["intro_video_url", "intro_video_aspect"])

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn("video-wrapper-portrait", html)
        self.assertIn('data-youtube-id="dQw4w9WgXcQ"', html)

    def test_landscape_watch_url_with_auto_aspect_omits_portrait_wrapper(self):
        self.teacher.intro_video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self.teacher.intro_video_aspect = self.teacher.VideoAspect.AUTO
        self.teacher.save(update_fields=["intro_video_url", "intro_video_aspect"])

        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        self.assertIn("video-wrapper", html)
        self.assertNotIn("video-wrapper-portrait", html)

    def test_explicit_portrait_and_landscape_aspect_overrides(self):
        self.teacher.intro_video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self.teacher.intro_video_aspect = self.teacher.VideoAspect.PORTRAIT
        self.teacher.save(update_fields=["intro_video_url", "intro_video_aspect"])

        html_portrait = self.client.get(
            reverse("portfolio:landing_page")
        ).content.decode()
        self.assertIn("video-wrapper-portrait", html_portrait)

        self.teacher.intro_video_url = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.teacher.intro_video_aspect = self.teacher.VideoAspect.LANDSCAPE
        self.teacher.save(update_fields=["intro_video_url", "intro_video_aspect"])

        html_landscape = self.client.get(
            reverse("portfolio:landing_page")
        ).content.decode()
        self.assertNotIn("video-wrapper-portrait", html_landscape)

    def test_how_it_works_step3_renders_meeting_platform_safely(self):
        cases = [
            ("https://meet.google.com/abc-defg-hij", "Google Meet session"),
            ("https://us02web.zoom.us/j/1234567890", "Zoom session"),
            ("https://zoom.us/j/1234567890", "Zoom session"),
            ("https://evil.com/meet.google.com/fake", "live video session"),
            ("https://example.com/zoom.us/room", "live video session"),
            ("", "live video session"),
        ]
        for meeting_url, expected_phrase in cases:
            with self.subTest(meeting_url=meeting_url):
                self.teacher.meeting_link = meeting_url
                self.teacher.save(update_fields=["meeting_link"])
                response = self.client.get(reverse("portfolio:landing_page"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_phrase)


class LandingPageCancellationModalTests(RoleTestCase):
    """Ensure Lesson Rates cancellation policy link opens #cancellationPolicyModal."""

    def test_cancellation_policy_trigger_and_modal_render_for_visitor_and_student(self):
        terms_anchor_url = (
            f"{reverse('portfolio:terms_of_service')}#cancellation-policy"
        )
        for client in (self.client, self.student_client):
            with self.subTest(authenticated=client is self.student_client):
                response = client.get(reverse("portfolio:landing_page"))
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn('data-bs-target="#cancellationPolicyModal"', html)
                self.assertIn('id="cancellationPolicyModal"', html)
                self.assertIn("24 hours", html)
                self.assertIn("48 hours", html)
                self.assertIn(f'href="{terms_anchor_url}"', html)


class LandingPageRatesClarityAndFallbackTests(RoleTestCase):
    """Ensure #rates stays uncluttered while signed-in modals carry USDT + fallback copy."""

    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("38.00")
        self.teacher.lesson_price_25 = Decimal("19.00")
        self.teacher.save(update_fields=["lesson_price", "lesson_price_25"])
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.min_topup_amount = Decimal("25.00")
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["min_topup_amount", "payments_enabled"])

    def test_rates_section_stays_clean_without_bordered_usdt_box_or_minimum_clutter(
        self,
    ):
        response = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()

        rates_start = html.index('id="rates"')
        rates_end = html.index("</section>", rates_start)
        rates_html = html[rates_start:rates_end]

        self.assertNotIn("rates-payment-strip", rates_html)
        self.assertNotIn("$1.00 minimum", rates_html)
        self.assertNotIn("$25.00", rates_html)
        self.assertNotIn("$20.00", rates_html)
        self.assertNotIn("paypal", html.lower())
        self.assertIn("rate-reassurance-note", rates_html)
        self.assertIn('data-bs-target="#cancellationPolicyModal"', rates_html)
        self.assertIn("Instant self-serve checkout with USDT (BEP-20).", rates_html)
        self.assertIn("Prefer another payment method?", rates_html)
        self.assertIn('data-bs-target="#quickContactModal"', rates_html)
        self.assertIn('data-quick-contact-topic="alternative_payment"', rates_html)

    def test_signed_in_student_modals_include_concise_usdt_note_and_draft_fallback(
        self,
    ):
        start_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher_user.username},
        )
        expected_cta = f"Message {self.teacher.display_name} directly"
        response = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("Instant self-serve checkout with USDT (BEP-20).", html)
        self.assertIn("Prefer another payment method?", html)
        self.assertIn(f'href="{start_url}?draft=', html)
        self.assertIn(expected_cta, html)
        # Only #topUpModal carries the general wallet minimum; #rates stays clean
        rates_start = html.index('id="rates"')
        rates_end = html.index("</section>", rates_start)
        rates_html = html[rates_start:rates_end]
        self.assertNotIn("rates-payment-strip", rates_html)
        self.assertIn(f'href="{start_url}?draft=', rates_html)
        self.assertNotIn('data-bs-target="#quickContactModal"', rates_html)

        # Teacher preview links to Portfolio Contact Settings rather than inviting self-inquiry
        teacher_res = self.teacher_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(teacher_res.status_code, 200)
        teacher_html = teacher_res.content.decode()
        teacher_rates = teacher_html[
            teacher_html.index('id="rates"') : teacher_html.index(
                "</section>", teacher_html.index('id="rates"')
            )
        ]
        self.assertIn("Edit Contact Channels", teacher_rates)
        self.assertNotIn(
            'data-quick-contact-topic="alternative_payment"', teacher_rates
        )


class LandingPageNextAvailableTimesTests(RoleTestCase):
    """Ensure homepage Next Available Times strip renders compact slot pills and Sign Up links."""

    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("40.00")
        self.teacher.lesson_price_25 = Decimal("22.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = None
        self.teacher.save()
        self.teacher_user.timezone = "UTC"
        self.teacher_user.save(update_fields=["timezone"])

    def test_homepage_next_available_times_strip_links_visitor_to_signup_and_book(
        self,
    ):
        from datetime import datetime, time, timedelta
        from urllib.parse import parse_qs, urlparse
        from zoneinfo import ZoneInfo

        from django.utils import timezone

        from booking.models import RegularAvailability

        future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=future_day.weekday(),
            start_time=time(10, 0),
            end_time=time(11, 0),
        )
        expected_start = datetime.combine(
            future_day, time(10, 0), tzinfo=ZoneInfo("UTC")
        )

        res = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")

        self.assertIn('id="next-times"', html)
        self.assertIn("Next Available Times", html)
        self.assertIn("See full calendar", html)
        self.assertIn(f'href="{reverse("portfolio:availability_preview")}"', html)
        self.assertIn("next-time-pill", html)

        # Guest rates and trial CTAs route to Sign Up, not Log In
        self.assertNotIn(f'{reverse("accounts:login")}?next=', html)

        slots = res.context["next_available_slots"]
        self.assertTrue(len(slots) >= 2)
        for slot in slots:
            parsed = urlparse(slot["cta_url"])
            self.assertEqual(parsed.path, reverse("accounts:student_signup"))
            next_target = parse_qs(parsed.query)["next"][0]
            parsed_next = urlparse(next_target)
            self.assertEqual(parsed_next.path, reverse("booking:student_booking"))
            next_qs = parse_qs(parsed_next.query)
            self.assertEqual(next_qs["lesson_option"], ["trial"])
            self.assertEqual(
                datetime.fromisoformat(next_qs["start_at"][0]), slot["start_at"]
            )
            self.assertIn("week_start", next_qs)
            self.assertIn(slot["cta_url"].replace("&", "&amp;"), html)

        first_next_qs = parse_qs(
            urlparse(parse_qs(urlparse(slots[0]["cta_url"]).query)["next"][0]).query
        )
        self.assertEqual(
            datetime.fromisoformat(first_next_qs["start_at"][0]), expected_start
        )

    def test_homepage_strip_uses_50_min_when_trial_disabled_and_direct_booking_for_student(
        self,
    ):
        from datetime import time, timedelta
        from urllib.parse import parse_qs, urlparse

        from django.utils import timezone

        from booking.models import RegularAvailability

        future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher,
            day_of_week=future_day.weekday(),
            start_time=time(14, 0),
            end_time=time(15, 0),
        )
        self.teacher.offers_trial = False
        self.teacher.save(update_fields=["offers_trial"])

        student_res = self.student_client.get(reverse("portfolio:landing_page"))
        self.assertEqual(student_res.status_code, 200)
        slots = student_res.context["next_available_slots"]
        self.assertTrue(len(slots) >= 1)
        parsed = urlparse(slots[0]["cta_url"])
        self.assertEqual(parsed.path, reverse("booking:student_booking"))
        qs = parse_qs(parsed.query)
        self.assertEqual(qs["lesson_option"], ["regular_50"])
        self.assertIn("start_at", qs)
        self.assertIn("week_start", qs)

    def test_homepage_strip_empty_state_when_no_upcoming_slots(self):
        res = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertIn("Next Available Times", html)
        self.assertIn(f'href="{reverse("portfolio:availability_preview")}"', html)
