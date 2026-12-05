from decimal import Decimal

from django.test import TestCase

from accounts.models import Tenant, User
from packages.models import PackageOffer
from packages.services import seed_standard_package_offers


class StandardPackageSeedingAndSignalTests(TestCase):
    def test_creating_teacher_seeds_four_standard_offers(self):
        teacher_user = User.objects.create_user(
            username="seed_signal_teacher",
            email="seed_signal_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        teacher = teacher_user.teacher_profile
        tenant = Tenant.objects.get(teacher_profile=teacher)

        offers = list(
            PackageOffer.objects.filter(
                tenant=tenant,
                offer_kind=PackageOffer.OfferKind.STANDARD,
            ).order_by("duration_minutes", "lesson_count")
        )
        self.assertEqual(len(offers), 4)

        actual = [
            (
                o.duration_minutes,
                o.lesson_count,
                o.discount_percent,
                o.validity_days,
                o.pricing_mode,
                o.visibility,
                o.is_active,
                o.teacher_id,
            )
            for o in offers
        ]
        expected = [
            (
                25,
                10,
                Decimal("5.00"),
                90,
                PackageOffer.PricingMode.DISCOUNT_PERCENT,
                PackageOffer.Visibility.PUBLIC,
                True,
                teacher.id,
            ),
            (
                25,
                20,
                Decimal("10.00"),
                180,
                PackageOffer.PricingMode.DISCOUNT_PERCENT,
                PackageOffer.Visibility.PUBLIC,
                True,
                teacher.id,
            ),
            (
                50,
                5,
                Decimal("5.00"),
                90,
                PackageOffer.PricingMode.DISCOUNT_PERCENT,
                PackageOffer.Visibility.PUBLIC,
                True,
                teacher.id,
            ),
            (
                50,
                10,
                Decimal("10.00"),
                180,
                PackageOffer.PricingMode.DISCOUNT_PERCENT,
                PackageOffer.Visibility.PUBLIC,
                True,
                teacher.id,
            ),
        ]
        self.assertEqual(actual, expected)

    def test_seed_standard_package_offers_is_idempotent_and_preserves_edits(self):
        teacher_user = User.objects.create_user(
            username="seed_idem_teacher",
            email="seed_idem_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        teacher = teacher_user.teacher_profile
        tenant = Tenant.objects.get(teacher_profile=teacher)

        offer_5x50 = PackageOffer.objects.get(
            tenant=tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )
        offer_5x50.discount_percent = Decimal("12.50")
        offer_5x50.is_active = False
        offer_5x50.save()

        # Re-seeding must not duplicate or overwrite existing teacher customizations
        seeded = seed_standard_package_offers(teacher)
        self.assertEqual(len(seeded), 4)
        self.assertEqual(
            PackageOffer.objects.filter(
                tenant=tenant,
                offer_kind=PackageOffer.OfferKind.STANDARD,
            ).count(),
            4,
        )
        offer_5x50.refresh_from_db()
        self.assertEqual(offer_5x50.discount_percent, Decimal("12.50"))
        self.assertFalse(offer_5x50.is_active)

    def test_updating_teacher_profile_does_not_duplicate_standard_offers(self):
        teacher_user = User.objects.create_user(
            username="seed_update_teacher",
            email="seed_update_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        teacher = teacher_user.teacher_profile
        teacher.lesson_price = Decimal("25.00")
        teacher.lesson_price_25 = Decimal("15.00")
        teacher.save()

        self.assertEqual(
            PackageOffer.objects.filter(
                teacher=teacher,
                offer_kind=PackageOffer.OfferKind.STANDARD,
            ).count(),
            4,
        )
