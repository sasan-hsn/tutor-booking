from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils.connection import ConnectionDoesNotExist

from accounts.models import Tenant, TermsAcceptance
from booking.models import Booking
from payments.models import (
    Order,
    Payment,
    PaymentAddress,
    Payout,
    TenantPaymentAccount,
)
from portfolio.models import TeacherProfile
from wallet.models import LedgerEntry, Wallet

FINANCIAL_MODELS = (
    Tenant,
    TermsAcceptance,
    TenantPaymentAccount,
    PaymentAddress,
    Order,
    Payment,
    Payout,
    Wallet,
    LedgerEntry,
)


class Command(BaseCommand):
    help = (
        "Verifies PR 5A database migration readiness and invariants: "
        "0 unapplied migrations, active PostgreSQL LedgerEntry immutability trigger, "
        "on_delete=PROTECT on all financial foreign keys, zero PaymentAddress records, "
        "zero UNPAID bookings, and payments_enabled=False on all tenants."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default="default",
            help='Target database alias to verify (default: "default").',
        )

    def handle(self, *args, **options):
        db = options["database"]
        errors = []

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 50))
        self.stdout.write(self.style.MIGRATE_HEADING("PR 5A Migration Verification"))
        self.stdout.write(f"Database: {db}")
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 50))

        try:
            conn = connections[db]
            conn.ensure_connection()
        except ConnectionDoesNotExist:
            raise CommandError(
                f"Database connection '{db}' does not exist in settings.DATABASES."
            )
        except Exception as ex:
            raise CommandError(f"Unable to connect to database '{db}': {ex}")

        self._check_migrations(conn, errors)
        self._check_immutability_trigger(conn, db, errors)
        self._check_financial_foreign_keys_protect(errors)
        self._check_zero_payment_addresses(db, errors)
        self._check_historical_bookings_classified(db, errors)
        self._check_tenants_pre_cutover(db, errors)

        self._render_summary(errors)

    def _check_migrations(self, conn, errors):
        self.stdout.write("\n[1/6] Schema Migrations (PR 1 - PR 5A)")
        executor = MigrationExecutor(conn)
        targets = executor.loader.graph.leaf_nodes()
        unapplied_plan = executor.migration_plan(targets)

        if unapplied_plan:
            for migration, _ in unapplied_plan:
                err = f"Unapplied migration: {migration.app_label}.{migration.name}"
                errors.append(err)
                self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
        else:
            self.stdout.write(
                self.style.SUCCESS("  [OK] All migrations applied (0 unapplied).")
            )

    def _check_immutability_trigger(self, conn, db, errors):
        self.stdout.write("\n[2/6] PostgreSQL LedgerEntry Immutability Trigger")
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT t.tgname, t.tgenabled
                FROM pg_trigger t
                JOIN pg_class c ON c.oid = t.tgrelid
                WHERE c.relname = 'wallet_ledgerentry'
                  AND t.tgname = 'trg_immutable_ledger_entry'
                  AND NOT t.tgisinternal;
                """)
            trigger_row = cursor.fetchone()

        if trigger_row is None:
            err = "Missing PostgreSQL trigger 'trg_immutable_ledger_entry' on wallet_ledgerentry."
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
            return

        _, tg_enabled = trigger_row
        if tg_enabled == "D":
            err = "PostgreSQL trigger 'trg_immutable_ledger_entry' is disabled."
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
            return

        update_blocked, delete_blocked = self._probe_immutability_trigger(conn, db)
        if not update_blocked:
            err = "Trigger probe failed: UPDATE on wallet_ledgerentry was not blocked."
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
        if not delete_blocked:
            err = "Trigger probe failed: DELETE on wallet_ledgerentry was not blocked."
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))

        if update_blocked and delete_blocked:
            self.stdout.write(
                self.style.SUCCESS(
                    "  [OK] Trigger 'trg_immutable_ledger_entry' active; UPDATE and DELETE blocked."
                )
            )

    def _probe_immutability_trigger(self, conn, db):
        User = get_user_model()
        with transaction.atomic(using=db):
            try:
                entry_id = (
                    LedgerEntry.objects.using(db).values_list("id", flat=True).first()
                )
                if entry_id is None:
                    wallet = Wallet.objects.using(db).first()
                    if wallet is None:
                        user = User.objects.using(db).first()
                        if user is None:
                            user = User.objects.using(db).bulk_create(
                                [
                                    User(
                                        username="__pr5a_probe_user__",
                                        password="!",
                                        role=User.Role.TEACHER,
                                    )
                                ]
                            )[0]
                        tenant = Tenant.objects.using(db).first()
                        if tenant is None:
                            profile = TeacherProfile.objects.using(db).first()
                            if profile is None:
                                profile = TeacherProfile.objects.using(db).bulk_create(
                                    [TeacherProfile(user=user)]
                                )[0]
                            tenant = Tenant.objects.using(db).bulk_create(
                                [
                                    Tenant(
                                        teacher_profile=profile,
                                        name="__pr5a_probe_tenant__",
                                    )
                                ]
                            )[0]
                        wallet = Wallet.objects.using(db).create(
                            tenant=tenant,
                            user=user,
                            currency="USD",
                        )
                    entry = LedgerEntry.objects.using(db).create(
                        tenant=wallet.tenant,
                        wallet=wallet,
                        entry_type=LedgerEntry.EntryType.CREDIT,
                        amount=Decimal("10.00"),
                        settled_after=wallet.settled_balance + Decimal("10.00"),
                        reserved_after=wallet.reserved_balance,
                        idempotency_key="__pr5a_trigger_probe__",
                        reference_id="__pr5a_trigger_probe__",
                        description="PR5A immutability trigger verification probe",
                    )
                    entry_id = entry.id

                update_blocked = self._exec_blocked_sql(
                    conn,
                    db,
                    "UPDATE wallet_ledgerentry SET amount = 100 WHERE id = %s;",
                    [entry_id],
                )
                delete_blocked = self._exec_blocked_sql(
                    conn,
                    db,
                    "DELETE FROM wallet_ledgerentry WHERE id = %s;",
                    [entry_id],
                )
                return update_blocked, delete_blocked
            finally:
                transaction.set_rollback(True, using=db)

    @staticmethod
    def _exec_blocked_sql(conn, db, sql, params):
        try:
            with transaction.atomic(using=db):
                with conn.cursor() as cursor:
                    cursor.execute(sql, params)
        except DatabaseError:
            return True
        return False

    def _check_financial_foreign_keys_protect(self, errors):
        self.stdout.write("\n[3/6] Financial Foreign Keys (on_delete=models.PROTECT)")
        violations = []
        checked_count = 0

        for model in FINANCIAL_MODELS:
            for field in model._meta.get_fields():
                if isinstance(field, models.ForeignKey):
                    checked_count += 1
                    if field.remote_field.on_delete is not models.PROTECT:
                        violations.append(
                            f"{model._meta.label}.{field.name} uses "
                            f"{field.remote_field.on_delete} instead of models.PROTECT"
                        )

        if violations:
            for violation in violations:
                errors.append(violation)
                self.stdout.write(self.style.ERROR(f"  [FAIL] {violation}"))
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"  [OK] All {checked_count} financial foreign key(s) enforce models.PROTECT."
                )
            )

    def _check_zero_payment_addresses(self, db, errors):
        self.stdout.write("\n[4/6] Zero PaymentAddress Invariant (Deferred to PR 5B)")
        addr_count = PaymentAddress.objects.using(db).count()
        if addr_count != 0:
            err = f"Expected 0 PaymentAddress records in PR 5A, found {addr_count}."
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
        else:
            self.stdout.write(self.style.SUCCESS("  [OK] PaymentAddress count: 0."))

    def _check_historical_bookings_classified(self, db, errors):
        self.stdout.write("\n[5/6] Historical Bookings Classification")
        bookings_qs = Booking.objects.using(db)
        total = bookings_qs.count()
        unpaid_count = bookings_qs.filter(
            payment_status=Booking.PaymentStatus.UNPAID
        ).count()
        legacy_count = bookings_qs.filter(
            payment_status=Booking.PaymentStatus.LEGACY_EXTERNAL
        ).count()
        not_required_count = bookings_qs.filter(
            payment_status=Booking.PaymentStatus.NOT_REQUIRED
        ).count()

        self.stdout.write(
            f"  Bookings: {total} total (LEGACY_EXTERNAL: {legacy_count}, "
            f"NOT_REQUIRED: {not_required_count}, UNPAID: {unpaid_count})"
        )

        if unpaid_count != 0:
            err = (
                f"Found {unpaid_count} booking(s) still in payment_status='UNPAID'. "
                "All historical paid bookings must be classified as 'LEGACY_EXTERNAL'."
            )
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
        else:
            self.stdout.write(self.style.SUCCESS("  [OK] Zero UNPAID bookings remain."))

    def _check_tenants_pre_cutover(self, db, errors):
        self.stdout.write("\n[6/6] Pre-Cutover Tenant State (PR 5C Gate)")
        tenants_qs = Tenant.objects.using(db)
        total_tenants = tenants_qs.count()
        enabled_tenants = tenants_qs.filter(payments_enabled=True).count()
        ledger_count = LedgerEntry.objects.using(db).count()

        self.stdout.write(
            f"  Tenants: {total_tenants} total (payments_enabled=True: {enabled_tenants}), "
            f"LedgerEntry count: {ledger_count}"
        )

        if enabled_tenants != 0:
            err = (
                f"Expected payments_enabled=False for all tenants during PR 5A, "
                f"found {enabled_tenants} tenant(s) with payments_enabled=True."
            )
            errors.append(err)
            self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "  [OK] All tenants remain in pre-cutover state (payments_enabled=False)."
                )
            )

    def _render_summary(self, errors):
        self.stdout.write(self.style.MIGRATE_HEADING("\n" + "=" * 50))
        if errors:
            self.stdout.write(
                self.style.ERROR(
                    f"PR 5A Verification Summary: FAILED ({len(errors)} error(s))"
                )
            )
            for err in errors:
                self.stdout.write(self.style.ERROR(f"  - {err}"))
            self.stdout.write(self.style.MIGRATE_HEADING("=" * 50))
            raise CommandError(
                f"PR 5A migration verification failed ({len(errors)} error(s))."
            )

        self.stdout.write(
            self.style.SUCCESS("PR 5A Verification Summary: PASSED (0 errors)")
        )
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 50))
