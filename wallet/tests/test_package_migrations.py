from decimal import Decimal

from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class LedgerEntryPackageAfterZeroRewriteMigrationTests(TransactionTestCase):
    migrate_from = [
        ("wallet", "0002_ledgerentry"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]
    migrate_to = [
        ("wallet", "0003_remove_wallet_wallet_settled_gte_reserved_and_more"),
        ("portfolio", "0011_teacherprofile_lesson_price_25"),
    ]

    def setUp(self):
        super().setUp()
        self.executor = MigrationExecutor(connection)
        self.executor.migrate(self.migrate_from)
        old_apps = self.executor.loader.project_state(self.migrate_from).apps

        OldUser = old_apps.get_model("accounts", "User")
        OldTeacherProfile = old_apps.get_model("portfolio", "TeacherProfile")
        OldTenant = old_apps.get_model("accounts", "Tenant")
        OldWallet = old_apps.get_model("wallet", "Wallet")
        OldLedgerEntry = old_apps.get_model("wallet", "LedgerEntry")

        teacher_user = OldUser.objects.create_user(
            username="mig_ledger_teacher",
            email="mig_ledger_teacher@example.com",
            password="testpassword123",
            role="teacher",
        )
        teacher, _ = OldTeacherProfile.objects.get_or_create(user=teacher_user)
        tenant, _ = OldTenant.objects.get_or_create(
            teacher_profile=teacher,
            defaults={"name": "Mig Ledger Tenant", "default_currency": "USD"},
        )
        student = OldUser.objects.create_user(
            username="mig_ledger_student",
            email="mig_ledger_student@example.com",
            password="testpassword123",
            role="student",
        )
        self.wallet = OldWallet.objects.create(
            tenant=tenant,
            user=student,
            settled_balance=Decimal("50.00"),
            reserved_balance=Decimal("10.00"),
        )
        self.entry = OldLedgerEntry.objects.create(
            tenant=tenant,
            wallet=self.wallet,
            entry_type="CREDIT",
            amount=Decimal("50.00"),
            settled_after=Decimal("50.00"),
            reserved_after=Decimal("0.00"),
            idempotency_key="mig-hist-credit-1",
            reference_id="hist_1",
            description="Historical ledger entry before package_after",
        )

        self.executor.loader.build_graph()
        self.executor.migrate(self.migrate_to)
        self.new_apps = self.executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        self.executor.loader.build_graph()
        self.executor.migrate(self.executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_migration_adds_package_after_without_rewriting_rows_and_preserves_trigger(
        self,
    ):
        NewLedgerEntry = self.new_apps.get_model("wallet", "LedgerEntry")
        NewWallet = self.new_apps.get_model("wallet", "Wallet")

        hist_entry = NewLedgerEntry.objects.get(pk=self.entry.pk)
        self.assertEqual(hist_entry.package_after, Decimal("0.00"))

        migrated_wallet = NewWallet.objects.get(pk=self.wallet.pk)
        self.assertEqual(migrated_wallet.package_balance, Decimal("0.00"))

        # Confirm trg_immutable_ledger_entry remains enforced on historical rows
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                NewLedgerEntry.objects.filter(pk=self.entry.pk).update(
                    amount=Decimal("99.00")
                )
