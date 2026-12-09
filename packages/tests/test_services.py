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


class StorefrontOfferContextBuilderTests(TestCase):
    def test_build_storefront_offer_context_separates_durations_and_filters_private_offers(
        self,
    ):
        from django.test import RequestFactory

        from packages.services import build_storefront_offer_context

        teacher_user = User.objects.create_user(
            username="ctx_teacher",
            email="ctx_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        teacher = teacher_user.teacher_profile
        teacher.lesson_price = Decimal("20.00")
        teacher.lesson_price_25 = Decimal("12.00")
        teacher.save()
        tenant = Tenant.objects.get(teacher_profile=teacher)
        tenant.payments_enabled = True
        tenant.save(update_fields=["payments_enabled"])

        student = User.objects.create_user(
            username="ctx_student",
            email="ctx_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        other_student = User.objects.create_user(
            username="ctx_other_student",
            email="ctx_other_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

        private_eligible = PackageOffer.objects.create(
            tenant=tenant,
            teacher=teacher,
            title="VIP 4-Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=4,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("15.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PRIVATE,
            is_active=True,
        )
        private_eligible.eligible_students.add(student)

        private_other = PackageOffer.objects.create(
            tenant=tenant,
            teacher=teacher,
            title="Other VIP Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=4,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("15.00"),
            validity_days=60,
            visibility=PackageOffer.Visibility.PRIVATE,
            is_active=True,
        )
        private_other.eligible_students.add(other_student)

        request = RequestFactory().get("/packages/my/?buy_offer=12")
        request.user = student

        ctx = build_storefront_offer_context(request, teacher=teacher, tenant=tenant)

        self.assertTrue(ctx["payments_enabled"])
        self.assertTrue(ctx["storefront_checkout_enabled"])
        self.assertTrue(ctx["is_student"])
        self.assertEqual(len(ctx["offers_50"]), 2)
        self.assertEqual(len(ctx["offers_25"]), 2)
        self.assertTrue(any(c["is_featured"] for c in ctx["offers_50"]))
        self.assertTrue(any(c["is_featured"] for c in ctx["offers_25"]))
        self.assertEqual(
            [c["offer"].id for c in ctx["private_offers"]], [private_eligible.id]
        )
        self.assertEqual(ctx["auto_buy_offer_id"], 12)
        for key in (
            "wallet_snapshot",
            "terms_required",
            "terms_accepted",
            "terms_version",
            "terms_html",
            "topup_has_active_address",
            "topup_min_amount",
            "topup_expiry_hours",
            "ingestion_enabled",
            "max_txid_attempts",
        ):
            self.assertIn(key, ctx)
