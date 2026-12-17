import io
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class LegacyExternalClassificationMigrationTests(TransactionTestCase):
    migrate_from = [
        ("booking", "0014_booking_dispute_reason_alter_booking_status"),
        ("payments", "0001_initial"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]
    migrate_to = [
        ("booking", "0015_classify_legacy_external_bookings"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]

    def _create_base_users_and_bookings(self, apps):
        User = apps.get_model("accounts", "User")
        TeacherProfile = apps.get_model("portfolio", "TeacherProfile")
        Tenant = apps.get_model("accounts", "Tenant")
        Booking = apps.get_model("booking", "Booking")

        teacher_user = User.objects.create(
            username="pr5a_mig_teacher",
            email="pr5a_mig_teacher@example.com",
            role="teacher",
            timezone="UTC",
        )
        teacher_profile = TeacherProfile.objects.create(user=teacher_user)
        tenant, _ = Tenant.objects.get_or_create(
            teacher_profile=teacher_profile,
            defaults={
                "name": "PR5A Mig Teacher",
                "payments_enabled": False,
                "default_currency": "USD",
            },
        )
        student_user = User.objects.create(
            username="pr5a_mig_student",
            email="pr5a_mig_student@example.com",
            role="student",
            timezone="UTC",
        )

        now = timezone.now()
        unpaid_confirmed = Booking.objects.create(
            student=student_user,
            teacher=teacher_profile,
            start_at=now + timedelta(days=1),
            end_at=now + timedelta(days=1, minutes=50),
            lesson_type="regular",
            status="confirmed",
            price=Decimal("30.00"),
            payment_status="UNPAID",
        )
        unpaid_completed = Booking.objects.create(
            student=student_user,
            teacher=teacher_profile,
            start_at=now - timedelta(days=2),
            end_at=now - timedelta(days=2) + timedelta(minutes=50),
            lesson_type="regular",
            status="completed",
            price=Decimal("30.00"),
            payment_status="UNPAID",
        )
        zero_trial = Booking.objects.create(
            student=student_user,
            teacher=teacher_profile,
            start_at=now + timedelta(days=3),
            end_at=now + timedelta(days=3, minutes=25),
            lesson_type="trial",
            status="pending",
            price=Decimal("0.00"),
            payment_status="NOT_REQUIRED",
        )
        return tenant, (unpaid_confirmed.pk, unpaid_completed.pk, zero_trial.pk)

    def _assert_booking_payment_statuses(
        self, apps, pks, *, expected_paid_status, expected_zero_status="NOT_REQUIRED"
    ):
        Booking = apps.get_model("booking", "Booking")
        unpaid_conf_pk, unpaid_comp_pk, zero_pk = pks
        self.assertEqual(
            Booking.objects.get(pk=unpaid_conf_pk).payment_status,
            expected_paid_status,
        )
        self.assertEqual(
            Booking.objects.get(pk=unpaid_comp_pk).payment_status,
            expected_paid_status,
        )
        self.assertEqual(
            Booking.objects.get(pk=zero_pk).payment_status,
            expected_zero_status,
        )

    def test_forward_migration_classifies_unpaid_bookings_and_preserves_not_required(
        self,
    ):
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(self.migrate_from)
            old_apps = executor.loader.project_state(self.migrate_from).apps
            _, pks = self._create_base_users_and_bookings(old_apps)
            OldPaymentAddress = old_apps.get_model("payments", "PaymentAddress")
            self.assertEqual(OldPaymentAddress.objects.count(), 0)

            executor.loader.build_graph()
            executor.migrate(self.migrate_to)
            new_apps = executor.loader.project_state(self.migrate_to).apps

            NewPaymentAddress = new_apps.get_model("payments", "PaymentAddress")
            self.assertEqual(NewPaymentAddress.objects.count(), 0)
            self._assert_booking_payment_statuses(
                new_apps, pks, expected_paid_status="LEGACY_EXTERNAL"
            )
        finally:
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())

    def test_forward_migration_aborts_when_payment_address_exists(self):
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(self.migrate_from)
            old_apps = executor.loader.project_state(self.migrate_from).apps
            tenant, pks = self._create_base_users_and_bookings(old_apps)
            OldPaymentAddress = old_apps.get_model("payments", "PaymentAddress")
            addr = OldPaymentAddress.objects.create(
                tenant=tenant,
                provider="crypto_usdt",
                address="0x1111111111111111111111111111111111111111",
                status="ACTIVE",
            )

            executor.loader.build_graph()
            with self.assertRaisesMessage(RuntimeError, "PaymentAddress"):
                executor.migrate(self.migrate_to)

            # Atomicity check: UNPAID bookings remain unchanged
            self._assert_booking_payment_statuses(
                old_apps, pks, expected_paid_status="UNPAID"
            )

            addr.delete()
        finally:
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())

    def test_reverse_migration_and_dry_run_plan_restore_unpaid_without_data_loss(self):
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(self.migrate_from)
            old_apps = executor.loader.project_state(self.migrate_from).apps
            _, pks = self._create_base_users_and_bookings(old_apps)

            executor.loader.build_graph()
            executor.migrate(self.migrate_to)
            applied_apps = executor.loader.project_state(self.migrate_to).apps

            # Dry-run rollback (--plan) shows unapply of 0015 without mutating data
            plan_out = io.StringIO()
            call_command("migrate", "booking", "0014", plan=True, stdout=plan_out)
            plan_output = plan_out.getvalue()
            self.assertIn(
                "booking.0015_classify_legacy_external_bookings",
                plan_output,
            )
            self.assertIn("Raw Python operation", plan_output)
            self._assert_booking_payment_statuses(
                applied_apps, pks, expected_paid_status="LEGACY_EXTERNAL"
            )

            # Execute actual reverse migration
            executor.loader.build_graph()
            executor.migrate(self.migrate_from)
            reverted_apps = executor.loader.project_state(self.migrate_from).apps
            RevertedBooking = reverted_apps.get_model("booking", "Booking")

            self.assertEqual(RevertedBooking.objects.count(), 3)
            self._assert_booking_payment_statuses(
                reverted_apps, pks, expected_paid_status="UNPAID"
            )
        finally:
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())
