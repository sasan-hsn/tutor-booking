import importlib
import io
from contextlib import contextmanager
from decimal import Decimal

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ManualTxhashBackfillMigrationTests(TransactionTestCase):
    migrate_from = [
        ("payments", "0003_blockchainscanstate_order_txid_attempt_count_and_more"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]
    migrate_to = [
        ("payments", "0004_backfill_manual_payment_txhash"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]

    @contextmanager
    def _migrated_to_pre_backfill(self):
        executor = MigrationExecutor(connection)
        try:
            executor.migrate(self.migrate_from)
            old_apps = executor.loader.project_state(self.migrate_from).apps
            yield executor, old_apps
        finally:
            executor.loader.build_graph()
            executor.migrate(executor.loader.graph.leaf_nodes())

    def _create_teacher_tenant(self, apps, index: int):
        User = apps.get_model("accounts", "User")
        TeacherProfile = apps.get_model("portfolio", "TeacherProfile")
        Tenant = apps.get_model("accounts", "Tenant")

        teacher = User.objects.create(
            username=f"backfill_teacher_{index}",
            email=f"backfill_t{index}@example.com",
            role="teacher",
            timezone="UTC",
        )
        tp = TeacherProfile.objects.create(user=teacher)
        tenant, _ = Tenant.objects.get_or_create(
            teacher_profile=tp,
            defaults={
                "name": f"Backfill Tenant {index}",
                "payments_enabled": True,
                "default_currency": "USD",
            },
        )
        return tenant

    def _create_tenants_and_students(self, apps):
        User = apps.get_model("accounts", "User")
        tenant1 = self._create_teacher_tenant(apps, 1)
        tenant2 = self._create_teacher_tenant(apps, 2)
        student = User.objects.create(
            username="backfill_student_1",
            email="backfill_s1@example.com",
            role="student",
            timezone="UTC",
        )
        return tenant1, tenant2, student

    def test_forward_migration_backfills_normalized_txhash_and_skips_non_hashes(self):
        with self._migrated_to_pre_backfill() as (executor, old_apps):
            tenant1, _, student = self._create_tenants_and_students(old_apps)
            OldPayment = old_apps.get_model("payments", "Payment")

            mixed_hash = "0x" + ("AbCdEf0123456789" * 4)
            url_hash = "0X" + ("DeAdBeEf" * 8)
            ext_only_hash = "0x" + ("1234abcd" * 8)

            p_mixed = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{mixed_hash}",
                gross_amount=Decimal("25.00"),
                net_amount=Decimal("25.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": mixed_hash},
            )
            p_url = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_https://bscscan.com/tx/{url_hash}",
                gross_amount=Decimal("30.00"),
                net_amount=Decimal("30.00"),
                status="COMPLETED",
                raw_metadata={
                    "reference_id": f"https://bscscan.com/tx/{url_hash}?chain=bsc"
                },
            )
            p_ext_only = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{ext_only_hash}",
                gross_amount=Decimal("35.00"),
                net_amount=Decimal("35.00"),
                status="COMPLETED",
                raw_metadata={},
            )
            p_non_hash = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_receipt_bank_wire_999",
                gross_amount=Decimal("40.00"),
                net_amount=Decimal("40.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": "receipt_bank_wire_999"},
            )
            p_short_hex = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_bsc_verified_0xdeadbeef",
                gross_amount=Decimal("40.00"),
                net_amount=Decimal("40.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": "bsc_verified_0xdeadbeef"},
            )
            p_wallet_addr = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=(
                    f"tenant_{tenant1.id}:manual_0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
                ),
                gross_amount=Decimal("40.00"),
                net_amount=Decimal("40.00"),
                status="COMPLETED",
                raw_metadata={
                    "reference_id": "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
                },
            )
            p_too_long = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_0x{'a' * 65}",
                gross_amount=Decimal("40.00"),
                net_amount=Decimal("40.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": f"0x{'a' * 65}"},
            )
            p_crypto_null = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{mixed_hash.lower()}:pending:legacy",
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status="NEEDS_REVIEW",
                raw_metadata={},
            )

            executor.loader.build_graph()
            executor.migrate(self.migrate_to)
            new_apps = executor.loader.project_state(self.migrate_to).apps
            NewPayment = new_apps.get_model("payments", "Payment")

            self.assertEqual(
                NewPayment.objects.get(pk=p_mixed.pk).txhash, mixed_hash.lower()
            )
            self.assertEqual(
                NewPayment.objects.get(pk=p_url.pk).txhash, url_hash.lower()
            )
            self.assertEqual(
                NewPayment.objects.get(pk=p_ext_only.pk).txhash, ext_only_hash.lower()
            )
            for non_hash_pk in (
                p_non_hash.pk,
                p_short_hex.pk,
                p_wallet_addr.pk,
                p_too_long.pk,
                p_crypto_null.pk,
            ):
                self.assertIsNone(NewPayment.objects.get(pk=non_hash_pk).txhash)

    def test_forward_migration_handles_collisions_and_is_idempotent(self):
        with self._migrated_to_pre_backfill() as (executor, old_apps):
            tenant1, tenant2, student = self._create_tenants_and_students(old_apps)
            OldPayment = old_apps.get_model("payments", "Payment")

            dup_hash_upper = "0x" + ("A" * 64)
            dup_hash_lower = "0x" + ("a" * 64)
            failed_hash_upper = "0x" + ("B" * 64)
            failed_hash_lower = "0x" + ("b" * 64)

            p_first = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{dup_hash_upper}",
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": dup_hash_upper},
            )
            p_collision = OldPayment.objects.create(
                tenant=tenant2,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant2.id}:manual_{dup_hash_lower}",
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": dup_hash_lower},
            )
            p_failed_1 = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{failed_hash_upper}",
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status="FAILED",
                raw_metadata={"reference_id": failed_hash_upper},
            )
            p_failed_2 = OldPayment.objects.create(
                tenant=tenant2,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant2.id}:manual_{failed_hash_lower}",
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status="FAILED",
                raw_metadata={"reference_id": failed_hash_lower},
            )

            executor.loader.build_graph()
            with self.assertLogs(
                "payments.migrations.0004_backfill_manual_payment_txhash",
                level="WARNING",
            ) as cm:
                executor.migrate(self.migrate_to)

            self.assertTrue(
                any(str(p_collision.pk) in msg for msg in cm.output),
                f"Expected collision warning for payment_id={p_collision.pk}, got {cm.output}",
            )

            new_apps = executor.loader.project_state(self.migrate_to).apps
            NewPayment = new_apps.get_model("payments", "Payment")

            self.assertEqual(
                NewPayment.objects.get(pk=p_first.pk).txhash, dup_hash_lower
            )
            self.assertIsNone(NewPayment.objects.get(pk=p_collision.pk).txhash)
            self.assertEqual(
                NewPayment.objects.get(pk=p_failed_1.pk).txhash, failed_hash_lower
            )
            self.assertEqual(
                NewPayment.objects.get(pk=p_failed_2.pk).txhash, failed_hash_lower
            )

            late_hash = "0x" + ("C" * 64)
            p_late = NewPayment.objects.create(
                tenant_id=tenant1.id,
                claimed_by_id=student.id,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{late_hash}",
                gross_amount=Decimal("50.00"),
                net_amount=Decimal("50.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": late_hash},
            )
            mig_module = importlib.import_module(
                "payments.migrations.0004_backfill_manual_payment_txhash"
            )
            with connection.schema_editor() as schema_editor:
                mig_module.backfill_manual_payment_txhash(new_apps, schema_editor)
                mig_module.backfill_manual_payment_txhash(new_apps, schema_editor)

            self.assertEqual(
                NewPayment.objects.get(pk=p_first.pk).txhash, dup_hash_lower
            )
            self.assertIsNone(NewPayment.objects.get(pk=p_collision.pk).txhash)
            self.assertEqual(
                NewPayment.objects.get(pk=p_late.pk).txhash, late_hash.lower()
            )

    def test_reverse_migration_clears_backfilled_manual_txhash_safely(self):
        with self._migrated_to_pre_backfill() as (executor, old_apps):
            tenant1, _, student = self._create_tenants_and_students(old_apps)
            OldPayment = old_apps.get_model("payments", "Payment")

            manual_hash = "0x" + ("D" * 64)
            crypto_hash = "0x" + ("e" * 64)

            p_manual = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="manual",
                external_id=f"tenant_{tenant1.id}:manual_{manual_hash}",
                gross_amount=Decimal("25.00"),
                net_amount=Decimal("25.00"),
                status="COMPLETED",
                raw_metadata={"reference_id": manual_hash},
            )
            p_crypto = OldPayment.objects.create(
                tenant=tenant1,
                claimed_by=student,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{crypto_hash}:0",
                txhash=crypto_hash,
                log_index=0,
                gross_amount=Decimal("25.00"),
                net_amount=Decimal("25.00"),
                status="COMPLETED",
                raw_metadata={},
            )

            executor.loader.build_graph()
            executor.migrate(self.migrate_to)
            applied_apps = executor.loader.project_state(self.migrate_to).apps
            AppliedPayment = applied_apps.get_model("payments", "Payment")
            self.assertEqual(
                AppliedPayment.objects.get(pk=p_manual.pk).txhash, manual_hash.lower()
            )

            plan_out = io.StringIO()
            call_command(
                "migrate",
                "payments",
                "0003_blockchainscanstate_order_txid_attempt_count_and_more",
                plan=True,
                stdout=plan_out,
            )
            self.assertIn("0004_backfill_manual_payment_txhash", plan_out.getvalue())

            executor.loader.build_graph()
            executor.migrate(self.migrate_from)
            reverted_apps = executor.loader.project_state(self.migrate_from).apps
            RevertedPayment = reverted_apps.get_model("payments", "Payment")

            self.assertEqual(RevertedPayment.objects.count(), 2)
            self.assertIsNone(RevertedPayment.objects.get(pk=p_manual.pk).txhash)
            self.assertEqual(
                RevertedPayment.objects.get(pk=p_crypto.pk).txhash, crypto_hash
            )
