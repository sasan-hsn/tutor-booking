from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from payments.services import validate_pr5c_prerequisites


class Command(BaseCommand):
    help = (
        "Strictly read-only PR 5C post-cutover verification: asserts active Terms "
        "version matches docs/legal/terms-of-service.md, ACTIVE PaymentAddress exists, "
        "Tenant.payments_enabled is True, zero UNPAID bookings remain, and "
        "reconcile_wallet_balances reports zero discrepancies."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-id",
            type=int,
            required=True,
            help="Primary key of the target Tenant.",
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]

        try:
            tenant = Tenant.objects.select_related("teacher_profile__user").get(
                pk=tenant_id
            )
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant with ID {tenant_id} does not exist.")

        report = validate_pr5c_prerequisites(tenant)
        errors = list(report["errors"])

        if not tenant.payments_enabled:
            errors.append(
                f"Tenant {tenant.id} has payments_enabled=False; expected True post-PR 5C."
            )

        if report["unpaid_bookings_count"] != 0:
            errors.append(
                f"Found {report['unpaid_bookings_count']} residual UNPAID booking(s) "
                f"on Tenant {tenant.id}; all must be LEGACY_EXTERNAL or settled."
            )

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))
        self.stdout.write(self.style.MIGRATE_HEADING("PR 5C Activation Verification"))
        self.stdout.write(f"Tenant:           {tenant.name} (ID: {tenant.id})")
        self.stdout.write(
            f"Terms Version:    {report['terms_version']} (settings: {settings.TERMS_CURRENT_VERSION})"
        )
        self.stdout.write(f"Active Address:   {report['active_address'] or 'NONE'}")
        self.stdout.write(f"payments_enabled: {tenant.payments_enabled}")
        self.stdout.write(f"UNPAID Bookings:  {report['unpaid_bookings_count']}")
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))

        if errors:
            for err in errors:
                self.stdout.write(self.style.ERROR(f"  [FAIL] {err}"))
            raise CommandError(
                f"PR 5C activation verification failed ({len(errors)} error(s))."
            )

        self.stdout.write(
            self.style.SUCCESS(
                "PR 5C Activation Verification Summary: PASSED (0 errors)"
            )
        )
