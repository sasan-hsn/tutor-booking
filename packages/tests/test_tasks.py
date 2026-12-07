from datetime import time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import mail
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import RegularAvailability
from booking.services import create_booking_with_hold
from notifications.models import Notification
from packages.models import PackageOffer, StudentPackage
from packages.services import extend_package_expiry
from packages.tasks import (
    expire_packages_task,
    forfeit_expired_packages_task,
    package_expiry_warning_task,
)
from wallet.models import LedgerEntry
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
)


class PackageLifecycleTaskTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_tasks",
            email="teacher_pkg_tasks@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save()

        self.student = User.objects.create_user(
            username="student_pkg_tasks",
            email="student_pkg_tasks@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("600.00"),
            idempotency_key="pkg-tasks-seed-600",
            reference_id="seed_600",
            description="Seed $600.00",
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
        used_credits=0,
        reserved_credits=0,
        recognized_amount=Decimal("0.00"),
        reserved_amount=Decimal("0.00"),
        status=StudentPackage.Status.ACTIVE,
        expires_at=None,
        grace_expires_at=None,
        expiry_warning_sent_at=None,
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
            regular_unit_price_snapshot=Decimal("20.00"),
            used_credits=used_credits,
            reserved_credits=reserved_credits,
            recognized_amount=recognized_amount,
            reserved_amount=reserved_amount,
            status=status,
            expires_at=expires_at,
            grace_expires_at=grace_expires_at,
            expiry_warning_sent_at=expiry_warning_sent_at,
        )
        lock_package_funds(
            self.wallet,
            total_paid - recognized_amount,
            idempotency_key=f"tasks-lock:{pkg.id}",
            description=f"Tasks lock {pkg.id}",
        )
        self.wallet.refresh_from_db()
        return pkg

    def test_settings_constants_and_celery_beat_schedule_present(self):
        self.assertEqual(settings.TERMS_CURRENT_VERSION, "2026.2")
        self.assertEqual(settings.PACKAGE_BOOKING_HORIZON_DAYS, 7)
        self.assertEqual(settings.PACKAGE_POST_EXPIRY_GRACE_DAYS, 7)
        self.assertEqual(settings.PACKAGE_EXPIRE_FORFEIT_DAYS, 30)
        self.assertEqual(settings.PACKAGE_EXPIRY_WARNING_DAYS, 7)

        scheduled_tasks = {
            cfg["task"] for cfg in settings.CELERY_BEAT_SCHEDULE.values()
        }
        self.assertIn("packages.tasks.expire_packages_task", scheduled_tasks)
        self.assertIn("packages.tasks.package_expiry_warning_task", scheduled_tasks)
        self.assertIn("packages.tasks.forfeit_expired_packages_task", scheduled_tasks)

    def test_expire_packages_task_respects_effective_expires_at_and_preserves_credit_holds(
        self,
    ):
        now = timezone.now()
        pkg_due = self._make_package(
            expires_at=now - timedelta(minutes=5),
            reserved_credits=1,
            reserved_amount=Decimal("18.00"),
        )
        pkg_in_grace = self._make_package(
            expires_at=now - timedelta(days=2),
            grace_expires_at=now + timedelta(days=5),
        )
        pkg_grace_ended = self._make_package(
            expires_at=now - timedelta(days=10),
            grace_expires_at=now - timedelta(hours=1),
        )
        pkg_never_expires = self._make_package(expires_at=None)
        pkg_future = self._make_package(expires_at=now + timedelta(days=5))

        expired_count = expire_packages_task(now=now)
        self.assertEqual(expired_count, 2)

        pkg_due.refresh_from_db()
        self.assertEqual(pkg_due.status, StudentPackage.Status.EXPIRED)
        self.assertEqual(pkg_due.reserved_credits, 1)
        self.assertEqual(pkg_due.reserved_amount, Decimal("18.00"))

        pkg_in_grace.refresh_from_db()
        self.assertEqual(pkg_in_grace.status, StudentPackage.Status.ACTIVE)

        pkg_grace_ended.refresh_from_db()
        self.assertEqual(pkg_grace_ended.status, StudentPackage.Status.EXPIRED)

        pkg_never_expires.refresh_from_db()
        pkg_future.refresh_from_db()
        self.assertEqual(pkg_never_expires.status, StudentPackage.Status.ACTIVE)
        self.assertEqual(pkg_future.status, StudentPackage.Status.ACTIVE)

    def test_package_expiry_warning_task_deduplicates_and_resets_on_extension(self):
        now = timezone.now()
        mail.outbox.clear()

        pkg_warn = self._make_package(
            expires_at=now + timedelta(days=5),
            used_credits=1,
            recognized_amount=Decimal("18.00"),
        )
        # No available credits -> skip
        pkg_full_reserved = self._make_package(
            total_credits=2,
            total_paid=Decimal("36.00"),
            reserved_credits=2,
            reserved_amount=Decimal("36.00"),
            expires_at=now + timedelta(days=3),
        )
        # Too far in future -> skip
        pkg_far = self._make_package(expires_at=now + timedelta(days=12))

        sent_1 = package_expiry_warning_task(now=now)
        self.assertEqual(sent_1, 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.student.email, mail.outbox[0].to)

        notif_qs = Notification.objects.filter(
            recipient=self.student,
            event_type=Notification.EventType.PACKAGE_EXPIRY_WARNING,
        )
        self.assertEqual(notif_qs.count(), 1)

        pkg_warn.refresh_from_db()
        self.assertEqual(pkg_warn.expiry_warning_sent_at, now)
        pkg_full_reserved.refresh_from_db()
        pkg_far.refresh_from_db()
        self.assertIsNone(pkg_full_reserved.expiry_warning_sent_at)
        self.assertIsNone(pkg_far.expiry_warning_sent_at)

        # Second run is deduplicated
        sent_2 = package_expiry_warning_task(now=now + timedelta(hours=12))
        self.assertEqual(sent_2, 0)
        self.assertEqual(len(mail.outbox), 1)

        # Extending expiry resets expiry_warning_sent_at so new warning fires on schedule
        new_expiry = now + timedelta(days=20)
        extend_package_expiry(
            tenant=self.tenant,
            package=pkg_warn,
            actor=self.teacher_user,
            new_expires_at=new_expiry,
            reason="Holiday extension",
            now=now,
        )
        sent_3 = package_expiry_warning_task(now=now + timedelta(days=15))
        self.assertEqual(sent_3, 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_forfeit_expired_packages_task_respects_grace_and_open_credit_holds(self):
        now = timezone.now()
        # Eligible: expired 35 days ago, 0 reserved, $72 remaining
        pkg_forfeit = self._make_package(
            total_credits=5,
            total_paid=Decimal("90.00"),
            used_credits=1,
            recognized_amount=Decimal("18.00"),
            status=StudentPackage.Status.EXPIRED,
            expires_at=now - timedelta(days=35),
        )
        # Ineligible: expires_at is -35d, but grace_expires_at is -25d (< 30d ago)
        pkg_grace_wait = self._make_package(
            status=StudentPackage.Status.EXPIRED,
            expires_at=now - timedelta(days=35),
            grace_expires_at=now - timedelta(days=25),
        )
        # Ineligible: expired 35d ago, but still has reserved_credits=1 (with real Booking)
        pkg_reserved_wait = self._make_package(
            status=StudentPackage.Status.ACTIVE,
            expires_at=now + timedelta(days=2),
        )
        tz = ZoneInfo(self.teacher_user.timezone)
        future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.get_or_create(
            teacher=self.teacher,
            day_of_week=future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        slot = timezone.datetime.combine(future_day, time(10, 0), tzinfo=tz)
        create_booking_with_hold(
            teacher=self.teacher,
            student=self.student,
            start_at=slot,
            lesson_option="regular_50",
            student_package_id=pkg_reserved_wait.id,
            now=now,
        )
        StudentPackage.objects.filter(pk=pkg_reserved_wait.pk).update(
            status=StudentPackage.Status.EXPIRED,
            expires_at=now - timedelta(days=35),
        )

        forfeited_count = forfeit_expired_packages_task(now=now)
        self.assertEqual(forfeited_count, 1)

        pkg_forfeit.refresh_from_db()
        self.assertEqual(pkg_forfeit.forfeited_at, now)
        self.assertEqual(pkg_forfeit.forfeited_amount, Decimal("72.00"))
        self.assertEqual(pkg_forfeit.remaining_value, Decimal("0.00"))

        forfeit_entries = LedgerEntry.objects.filter(
            entry_type=LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT
        )
        self.assertEqual(forfeit_entries.count(), 1)
        entry = forfeit_entries.first()
        self.assertEqual(entry.amount, Decimal("72.00"))
        self.assertEqual(
            entry.idempotency_key,
            f"tenant:{self.tenant.id}:package:{pkg_forfeit.id}:forfeit",
        )

        pkg_grace_wait.refresh_from_db()
        pkg_reserved_wait.refresh_from_db()
        self.assertIsNone(pkg_grace_wait.forfeited_at)
        self.assertIsNone(pkg_reserved_wait.forfeited_at)

        # Idempotent re-run does nothing
        self.assertEqual(forfeit_expired_packages_task(now=now + timedelta(days=1)), 0)
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])
