from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from packages.models import PackageOffer, StudentPackage
from wallet.models import LedgerEntry, Wallet


class WalletPackageFieldAndConstraintTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="w_pkg_teacher",
            email="w_pkg_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.student = User.objects.create_user(
            username="w_pkg_student",
            email="w_pkg_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )

    def test_wallet_available_balance_subtracts_package_balance(self):
        wallet = Wallet.objects.create(
            tenant=self.tenant,
            user=self.student,
            settled_balance=Decimal("100.00"),
            reserved_balance=Decimal("20.00"),
            package_balance=Decimal("50.00"),
        )
        self.assertEqual(wallet.available_balance, Decimal("30.00"))

    def test_wallet_package_balance_constraints(self):
        wallet = Wallet.objects.create(
            tenant=self.tenant,
            user=self.student,
            settled_balance=Decimal("100.00"),
            reserved_balance=Decimal("40.00"),
            package_balance=Decimal("60.00"),
        )
        self.assertEqual(wallet.available_balance, Decimal("0.00"))

        # Negative package_balance prohibited
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.filter(pk=wallet.pk).update(
                    package_balance=Decimal("-0.01")
                )

        # settled_balance < reserved_balance + package_balance prohibited
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.filter(pk=wallet.pk).update(
                    package_balance=Decimal("60.01")
                )

    def test_ledger_entry_has_package_after_and_six_package_entry_types(self):
        wallet = Wallet.objects.create(
            tenant=self.tenant,
            user=self.student,
            settled_balance=Decimal("90.00"),
            reserved_balance=Decimal("0.00"),
            package_balance=Decimal("90.00"),
        )
        expected_types = {
            "PACKAGE_LOCK",
            "PACKAGE_CONSUME",
            "PACKAGE_CLAWBACK",
            "PACKAGE_RELEASE",
            "PACKAGE_WAIVER",
            "PACKAGE_EXPIRE_FORFEIT",
        }
        self.assertTrue(expected_types.issubset(set(LedgerEntry.EntryType.values)))

        entry = LedgerEntry.objects.create(
            tenant=self.tenant,
            wallet=wallet,
            entry_type=LedgerEntry.EntryType.PACKAGE_LOCK,
            amount=Decimal("90.00"),
            settled_after=Decimal("90.00"),
            reserved_after=Decimal("0.00"),
            package_after=Decimal("90.00"),
            idempotency_key=f"tenant:{self.tenant.id}:package:1:lock",
            reference_id="package_1",
            description="Lock package funds",
        )
        self.assertEqual(entry.package_after, Decimal("90.00"))

    def test_booking_student_package_fk_uses_protect(self):
        offer = PackageOffer.objects.filter(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
        ).first()
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=offer,
            title=offer.title,
            duration_minutes=offer.duration_minutes,
            total_credits=offer.lesson_count,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
        )
        start_at = timezone.now() + timedelta(days=2)
        booking = Booking.objects.create(
            student=self.student,
            teacher=self.teacher,
            student_package=pkg,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=offer.duration_minutes),
            duration_minutes=offer.duration_minutes,
            price=Decimal("18.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("18.00"),
        )
        self.assertEqual(booking.student_package, pkg)
        with self.assertRaises(ProtectedError):
            pkg.delete()
