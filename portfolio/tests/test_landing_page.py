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
        self.assertContains(response, "First trial session free")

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

        # Paid trial -> login redirect for logged-out visitor
        anon_paid_res = self.client.get(reverse("portfolio:landing_page"))
        self.assertContains(
            anon_paid_res,
            f'{reverse("accounts:login")}?next=/?buy_single=trial',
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
            f'{reverse("accounts:login")}?next=/?buy_offer={offer.id}',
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
