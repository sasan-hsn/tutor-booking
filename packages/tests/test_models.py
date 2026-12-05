from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from packages.models import PackageOffer, StudentPackage, StudentPackageExpiryLog
from packages.services import ResolvedOfferPrice, resolve_offer_price
from payments.models import Order


class PackageOfferModelAndPricingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="pkg_teacher",
            email="pkg_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("19.00")
        cls.teacher.lesson_price_25 = Decimal("11.00")
        cls.teacher.save()
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

        cls.student = User.objects.create_user(
            username="pkg_student",
            email="pkg_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )

    def _make_offer(self, **overrides):
        defaults = {
            "tenant": self.tenant,
            "teacher": self.teacher,
            "title": "Custom 5 Pack",
            "offer_kind": PackageOffer.OfferKind.CUSTOM,
            "lesson_format": PackageOffer.LessonFormat.ONE_ON_ONE,
            "duration_minutes": 50,
            "lesson_count": 5,
            "pricing_mode": PackageOffer.PricingMode.DISCOUNT_PERCENT,
            "discount_percent": Decimal("5.00"),
            "validity_days": 90,
            "visibility": PackageOffer.Visibility.PUBLIC,
        }
        defaults.update(overrides)
        return PackageOffer.objects.create(**defaults)

    def test_resolve_offer_price_discount_percent_unit_first_round_half_up(self):
        offer = self._make_offer(
            lesson_count=5,
            discount_percent=Decimal("5.00"),
        )
        resolved = resolve_offer_price(offer)
        self.assertEqual(
            resolved,
            ResolvedOfferPrice(
                unit_price=Decimal("18.05"),
                total_price=Decimal("90.25"),
                regular_unit_price=Decimal("19.00"),
                is_exact_division=True,
            ),
        )

        # Verify ROUND_HALF_UP on half-cent boundary: 10.05 * 0.95 = 9.5475 -> 9.55
        self.teacher.lesson_price = Decimal("10.05")
        resolved_half = resolve_offer_price(offer, teacher=self.teacher)
        self.assertEqual(resolved_half.unit_price, Decimal("9.55"))
        self.assertEqual(resolved_half.total_price, Decimal("47.75"))
        self.assertTrue(resolved_half.is_exact_division)

    def test_resolve_offer_price_fixed_price_and_bounds(self):
        offer = self._make_offer(
            duration_minutes=25,
            lesson_count=3,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            discount_percent=None,
            fixed_total_price=Decimal("10.00"),
        )
        # base_rate = 11.00 * 3 = 33.00 >= 10.00
        resolved = resolve_offer_price(offer)
        self.assertEqual(resolved.total_price, Decimal("10.00"))
        self.assertEqual(resolved.unit_price, Decimal("3.33"))
        self.assertEqual(resolved.regular_unit_price, Decimal("11.00"))
        self.assertFalse(resolved.is_exact_division)

        exact_offer = self._make_offer(
            duration_minutes=25,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            discount_percent=None,
            fixed_total_price=Decimal("22.00"),
        )
        resolved_exact = resolve_offer_price(exact_offer)
        self.assertEqual(resolved_exact.unit_price, Decimal("11.00"))
        self.assertEqual(resolved_exact.total_price, Decimal("22.00"))
        self.assertTrue(resolved_exact.is_exact_division)

        # Exceeding lesson_count * base_rate must fail
        over_max = self._make_offer(
            duration_minutes=25,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            discount_percent=None,
            fixed_total_price=Decimal("22.01"),
        )
        with self.assertRaises(ValidationError):
            resolve_offer_price(over_max)

    def test_resolve_offer_price_enforces_positive_base_rate_and_one_dollar_floor(self):
        offer = self._make_offer(
            duration_minutes=50,
            lesson_count=2,
            discount_percent=Decimal("10.00"),
        )
        self.teacher.lesson_price = Decimal("0.50")
        with self.assertRaises(ValidationError):
            resolve_offer_price(offer, teacher=self.teacher)

        self.teacher.lesson_price = Decimal("0.00")
        with self.assertRaises(ValidationError):
            resolve_offer_price(offer, teacher=self.teacher)

    def test_package_offer_db_constraints(self):
        # lesson_count < 2
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(lesson_count=1)

        # lesson_count > 100
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(lesson_count=101)

        # invalid duration
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(duration_minutes=30)

        # discount > 90.00 or < 0.00
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(discount_percent=Decimal("90.01"))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(discount_percent=Decimal("-0.01"))

        # fixed_total_price < 1.00
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(
                    pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
                    discount_percent=None,
                    fixed_total_price=Decimal("0.99"),
                )

        # validity_days out of 1..365
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(validity_days=0)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(validity_days=366)

        # Nullable validity_days (never expires) is allowed
        no_expiry = self._make_offer(validity_days=None)
        self.assertIsNone(no_expiry.validity_days)

    def test_unique_standard_package_offer_per_tenant_constraint(self):
        self._make_offer(
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=7,
            title="Std 7",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_offer(
                    offer_kind=PackageOffer.OfferKind.STANDARD,
                    duration_minutes=50,
                    lesson_count=7,
                    title="Dup Std 7",
                )

        # Multiple CUSTOM offers with same duration & lesson_count are permitted
        c1 = self._make_offer(duration_minutes=50, lesson_count=7, title="Custom 7a")
        c2 = self._make_offer(duration_minutes=50, lesson_count=7, title="Custom 7b")
        self.assertNotEqual(c1.pk, c2.pk)

    def test_inactive_offer_can_be_cleaned_even_if_teacher_lowers_base_rate(self):
        offer = self._make_offer(
            duration_minutes=50,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            discount_percent=None,
            fixed_total_price=Decimal("30.00"),
            is_active=True,
        )
        # Teacher lowers regular 50m rate from 19.00 -> 10.00 (2 * 10 = 20 < 30)
        self.teacher.lesson_price = Decimal("10.00")
        self.teacher.save()
        try:
            with self.assertRaises(ValidationError):
                offer.full_clean()
            offer.is_active = False
            offer.full_clean()
        finally:
            self.teacher.lesson_price = Decimal("19.00")
            self.teacher.save()


class StudentPackageAndExpiryLogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="sp_teacher",
            email="sp_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        cls.teacher = cls.teacher_user.teacher_profile
        cls.teacher.lesson_price = Decimal("20.00")
        cls.teacher.save()
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

        cls.student = User.objects.create_user(
            username="sp_student",
            email="sp_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )
        cls.offer = PackageOffer.objects.create(
            tenant=cls.tenant,
            teacher=cls.teacher,
            title="5-Lesson Pack (50 min)",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=5,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=Decimal("10.00"),
            validity_days=90,
        )

    def _make_package(self, **overrides):
        defaults = {
            "tenant": self.tenant,
            "student": self.student,
            "teacher": self.teacher,
            "source_offer": self.offer,
            "title": "5-Lesson Pack (50 min)",
            "lesson_format": "ONE_ON_ONE",
            "duration_minutes": 50,
            "currency": "USD",
            "total_credits": 5,
            "total_paid": Decimal("90.00"),
            "regular_unit_price_snapshot": Decimal("20.00"),
        }
        defaults.update(overrides)
        return StudentPackage.objects.create(**defaults)

    def test_computed_properties_and_effective_expires_at(self):
        now = timezone.now()
        exp = now + timedelta(days=30)
        grace = now + timedelta(days=37)
        pkg = self._make_package(
            used_credits=2,
            reserved_credits=1,
            recognized_amount=Decimal("36.00"),
            reserved_amount=Decimal("18.00"),
            expires_at=exp,
            grace_expires_at=grace,
        )
        self.assertEqual(pkg.available_credits, 2)
        self.assertEqual(pkg.remaining_value, Decimal("54.00"))
        self.assertEqual(pkg.effective_expires_at, grace)

        pkg_no_grace = self._make_package(expires_at=exp, grace_expires_at=None)
        self.assertEqual(pkg_no_grace.effective_expires_at, exp)

        pkg_no_expiry = self._make_package(expires_at=None, grace_expires_at=grace)
        self.assertIsNone(pkg_no_expiry.effective_expires_at)

    def test_unique_student_package_per_source_order_constraint(self):
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("90.00"),
            currency="USD",
            idempotency_key="order-pkg-uniq-1",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        self._make_package(source_order=order)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_package(source_order=order)

        # Multiple packages without source_order (e.g. wallet-only purchases) are allowed
        p1 = self._make_package(source_order=None)
        p2 = self._make_package(source_order=None)
        self.assertNotEqual(p1.pk, p2.pk)

    def test_student_package_credit_and_value_constraints(self):
        # total_paid < 1.00
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_package(total_paid=Decimal("0.99"))

        # used_credits > total_credits
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_package(used_credits=6)

        # used_credits + reserved_credits > total_credits
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_package(used_credits=3, reserved_credits=3)

        # Negative amount fields
        for field in (
            "recognized_amount",
            "reserved_amount",
            "clawback_consumed_amount",
            "refunded_amount",
            "forfeited_amount",
        ):
            with self.assertRaises(IntegrityError, msg=field):
                with transaction.atomic():
                    self._make_package(**{field: Decimal("-0.01")})

        # Value conservation violation: sum > total_paid
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._make_package(
                    total_paid=Decimal("90.00"),
                    recognized_amount=Decimal("36.00"),
                    reserved_amount=Decimal("18.00"),
                    clawback_consumed_amount=Decimal("10.00"),
                    refunded_amount=Decimal("20.00"),
                    forfeited_amount=Decimal("6.01"),
                )

        # Exact conservation == total_paid succeeds
        exact = self._make_package(
            total_paid=Decimal("90.00"),
            recognized_amount=Decimal("36.00"),
            reserved_amount=Decimal("18.00"),
            clawback_consumed_amount=Decimal("10.00"),
            refunded_amount=Decimal("20.00"),
            forfeited_amount=Decimal("6.00"),
        )
        self.assertEqual(exact.remaining_value, Decimal("18.00"))

    def test_protect_foreign_keys_and_expiry_log(self):
        pkg = self._make_package(expires_at=timezone.now() + timedelta(days=30))
        log = StudentPackageExpiryLog.objects.create(
            package=pkg,
            actor=self.teacher_user,
            previous_expires_at=pkg.expires_at,
            new_expires_at=pkg.expires_at + timedelta(days=14),
            reason="Travel extension",
        )
        self.assertEqual(log.package, pkg)

        with self.assertRaises(ProtectedError):
            self.offer.delete()
        with self.assertRaises(ProtectedError):
            pkg.delete()
