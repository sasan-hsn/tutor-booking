from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from payments.services import enable_tenant_payments


class Command(BaseCommand):
    help = (
        "PR 5C production activation: verifies Terms deliverable, active BEP-20 "
        "PaymentAddress, and zero wallet reconciliation drift; migrates any residual "
        "UNPAID bookings to LEGACY_EXTERNAL; and sets Tenant.payments_enabled = True."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-id",
            type=int,
            required=True,
            help="Primary key of the target Tenant.",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            default=False,
            help=(
                "Persist changes to the database. Without --confirm, runs prerequisite "
                "checks and residual booking scan in dry-run mode."
            ),
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        confirm = options["confirm"]

        try:
            result = enable_tenant_payments(tenant_id=tenant_id, confirm=confirm)
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant with ID {tenant_id} does not exist.")
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages))

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 60))
        self.stdout.write(
            self.style.MIGRATE_HEADING("PR 5C Tenant Payments Activation")
        )
        self.stdout.write(
            f"Tenant:           {result['tenant_name']} (ID: {result['tenant_id']})"
        )
        self.stdout.write(f"Terms Version:    {result['terms_version']}")
        self.stdout.write(f"Active Address:   {result['active_address']}")
        self.stdout.write(f"UNPAID Bookings:  {result['unpaid_bookings_found']}")
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 60))

        if not confirm:
            self.stdout.write(
                self.style.WARNING(
                    "[DRY RUN] Prerequisites verified. No database changes were written. "
                    "Pass '--confirm' to migrate residual UNPAID bookings and set "
                    "payments_enabled=True."
                )
            )
            return

        if result["already_enabled"]:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Tenant {result['tenant_id']} already enabled "
                    f"(payments_enabled=True). Cleaned {result['migrated_bookings_count']} "
                    "residual UNPAID booking(s)."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Activated payments_enabled=True for Tenant {result['tenant_id']} "
                    f"(migrated {result['migrated_bookings_count']} residual UNPAID "
                    "booking(s) to LEGACY_EXTERNAL)."
                )
            )
