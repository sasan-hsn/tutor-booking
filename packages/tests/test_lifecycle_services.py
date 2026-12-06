from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from packages.exceptions import PackageCancellationError, ZeroRefundCancellationError
from packages.models import PackageOffer, StudentPackage, StudentPackageExpiryLog
from packages.services import cancel_student_package, extend_package_expiry
from wallet.models import LedgerEntry
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
)


class PackageLifecycleServiceTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_life",
            email="teacher_pkg_life@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.offers_trial = False
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.student = User.objects.create_user(
            username="student_pkg_life",
            email="student_pkg_life@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("300.00"),
            idempotency_key="pkg-life-seed-300",
            reference_id="seed_300",
            description="Seed $300.00",
        )
        self.offer_50 = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

    def _make_package(
        self,
        *,
        total_credits=5,
        total_paid=Decimal("90.00"),
        regular_unit_price=Decimal("20.00"),
        used_credits=0,
        reserved_credits=0,
        recognized_amount=Decimal("0.00"),
        reserved_amount=Decimal("0.00"),
        status=StudentPackage.Status.ACTIVE,
        expires_at=None,
        grace_expires_at=None,
        expiry_warning_sent_at=None,
        forfeited_at=None,
    ) -> StudentPackage:
        pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=self.offer_50,
            title="5-Lesson Pack (50 min)",
            duration_minutes=50,
            total_credits=total_credits,
            total_paid=total_paid,
            regular_unit_price_snapshot=regular_unit_price,
            used_credits=used_credits,
            reserved_credits=reserved_credits,
            recognized_amount=recognized_amount,
            reserved_amount=reserved_amount,
            status=status,
            expires_at=expires_at,
            grace_expires_at=grace_expires_at,
            expiry_warning_sent_at=expiry_warning_sent_at,
            forfeited_at=forfeited_at,
        )
        lock_package_funds(
            self.wallet,
            total_paid - recognized_amount,
            idempotency_key=f"life-lock:{pkg.id}",
            description=f"Life lock {pkg.id}",
        )
        self.wallet.refresh_from_db()
        return pkg

    def test_cancel_student_package_applies_clawback_and_releases_net_refund(self):
        now = timezone.now()
        # 5 lessons @ $18.00 = $90.00 paid; regular = $20.00.
        # 2 used -> $36.00 recognized, remaining_value = $54.00.
        # used_at_regular = 2 * $20.00 = $40.00 -> refund = $90 - $40 = $50.00, clawback = $4.00.
        pkg = self._make_package(
            total_credits=5,
            total_paid=Decimal("90.00"),
            regular_unit_price=Decimal("20.00"),
            used_credits=2,
            recognized_amount=Decimal("36.00"),
            expires_at=now + timedelta(days=30),
        )

        result = cancel_student_package(
            tenant=self.tenant,
            package=pkg,
            student=self.student,
            now=now,
        )
        self.assertEqual(result.refund_amount, Decimal("50.00"))
        self.assertEqual(result.clawback_amount, Decimal("4.00"))
        self.assertEqual(
            result.clawback_entry.entry_type, LedgerEntry.EntryType.PACKAGE_CLAWBACK
        )
        self.assertEqual(
            result.clawback_entry.idempotency_key,
            f"tenant:{self.tenant.id}:package:{pkg.id}:clawback",
        )
        self.assertEqual(
            result.release_entry.entry_type, LedgerEntry.EntryType.PACKAGE_RELEASE
        )
        self.assertEqual(
            result.release_entry.idempotency_key,
            f"tenant:{self.tenant.id}:package:{pkg.id}:release",
        )

        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.CANCELLED_REFUNDED)
        self.assertEqual(pkg.cancelled_at, now)
        self.assertEqual(pkg.clawback_consumed_amount, Decimal("4.00"))
        self.assertEqual(pkg.refunded_amount, Decimal("50.00"))
        self.assertEqual(pkg.remaining_value, Decimal("0.00"))

        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.package_balance, Decimal("0.00"))
        self.assertEqual(self.wallet.settled_balance, Decimal("296.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("296.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_cancel_student_package_skips_zero_clawback_and_blocks_zero_refund(self):
        now = timezone.now()
        # 0 used -> remaining $90.00, refund = $90.00, clawback = $0.00 (no PACKAGE_CLAWBACK row!)
        pkg_unused = self._make_package(
            total_credits=5,
            total_paid=Decimal("90.00"),
            regular_unit_price=Decimal("20.00"),
            used_credits=0,
            recognized_amount=Decimal("0.00"),
            expires_at=now + timedelta(days=30),
        )
        res = cancel_student_package(
            tenant=self.tenant,
            package=pkg_unused,
            student=self.student,
            now=now,
        )
        self.assertIsNone(res.clawback_entry)
        self.assertEqual(res.clawback_amount, Decimal("0.00"))
        self.assertEqual(res.refund_amount, Decimal("90.00"))
        self.assertEqual(
            LedgerEntry.objects.filter(
                entry_type=LedgerEntry.EntryType.PACKAGE_CLAWBACK
            ).count(),
            0,
        )

        # Heavily used: 50% off ($50.00 for 5x$20), 3 used -> used_at_regular=$60 >= $50 -> $0 refund -> blocked!
        pkg_zero_refund = self._make_package(
            total_credits=5,
            total_paid=Decimal("50.00"),
            regular_unit_price=Decimal("20.00"),
            used_credits=3,
            recognized_amount=Decimal("30.00"),
            expires_at=now + timedelta(days=30),
        )
        with self.assertRaises(ZeroRefundCancellationError):
            cancel_student_package(
                tenant=self.tenant,
                package=pkg_zero_refund,
                student=self.student,
                now=now,
            )
        pkg_zero_refund.refresh_from_db()
        self.assertEqual(pkg_zero_refund.status, StudentPackage.Status.ACTIVE)

    def test_cancel_student_package_rejects_expired_grace_and_reserved_bookings(self):
        now = timezone.now()
        pkg_expired_time = self._make_package(expires_at=now - timedelta(hours=1))
        with self.assertRaises(PackageCancellationError):
            cancel_student_package(
                tenant=self.tenant,
                package=pkg_expired_time,
                student=self.student,
                now=now,
            )

        pkg_reserved = self._make_package(
            reserved_credits=1,
            reserved_amount=Decimal("18.00"),
            expires_at=now + timedelta(days=20),
        )
        with self.assertRaises(PackageCancellationError):
            cancel_student_package(
                tenant=self.tenant,
                package=pkg_reserved,
                student=self.student,
                now=now,
            )

    def test_extend_package_expiry_reactivates_resets_warning_and_enforces_bounds(self):
        now = timezone.now()
        old_expiry = now - timedelta(days=3)
        pkg = self._make_package(
            status=StudentPackage.Status.EXPIRED,
            expires_at=old_expiry,
            grace_expires_at=now + timedelta(days=2),
            expiry_warning_sent_at=now - timedelta(days=10),
        )

        # Lower bound: cannot extend to <= max(now, expires_at)
        with self.assertRaises(ValidationError):
            extend_package_expiry(
                tenant=self.tenant,
                package=pkg,
                actor=self.teacher_user,
                new_expires_at=now,
                reason="Too early",
                now=now,
            )

        # Upper bound: cannot extend > now + 365 days
        with self.assertRaises(ValidationError):
            extend_package_expiry(
                tenant=self.tenant,
                package=pkg,
                actor=self.teacher_user,
                new_expires_at=now + timedelta(days=366),
                reason="Too far",
                now=now,
            )

        new_expiry = now + timedelta(days=30)
        log = extend_package_expiry(
            tenant=self.tenant,
            package=pkg,
            actor=self.teacher_user,
            new_expires_at=new_expiry,
            reason="Student travel extension",
            now=now,
        )
        self.assertIsInstance(log, StudentPackageExpiryLog)
        self.assertEqual(log.previous_expires_at, old_expiry)
        self.assertEqual(log.new_expires_at, new_expiry)
        self.assertEqual(log.reason, "Student travel extension")

        pkg.refresh_from_db()
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg.expires_at, new_expiry)
        self.assertIsNone(pkg.expiry_warning_sent_at)
        self.assertIsNone(pkg.grace_expires_at)

        # Cannot shorten an active future expiry
        with self.assertRaises(ValidationError):
            extend_package_expiry(
                tenant=self.tenant,
                package=pkg,
                actor=self.teacher_user,
                new_expires_at=now + timedelta(days=15),
                reason="Shortening attempt",
                now=now,
            )

        # Rejects EXHAUSTED, CANCELLED_REFUNDED, forfeited, and expires_at=None
        for mut in (
            {"status": StudentPackage.Status.EXHAUSTED},
            {"status": StudentPackage.Status.CANCELLED_REFUNDED},
            {"status": StudentPackage.Status.EXPIRED, "forfeited_at": now},
            {"status": StudentPackage.Status.ACTIVE, "expires_at": None},
        ):
            StudentPackage.objects.filter(pk=pkg.pk).update(**mut)
            pkg.refresh_from_db()
            with self.assertRaises(ValidationError):
                extend_package_expiry(
                    tenant=self.tenant,
                    package=pkg,
                    actor=self.teacher_user,
                    new_expires_at=now + timedelta(days=60),
                    reason="Invalid state",
                    now=now,
                )
