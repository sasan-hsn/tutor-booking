from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from payments.providers.crypto_usdt import enable_crypto_ingestion


class Command(BaseCommand):
    help = (
        "PR 6 crypto ingestion activation: verifies Tenant.payments_enabled, active "
        "crypto_usdt PaymentAddress, distinct Primary/Secondary BSC RPC URLs, and live "
        "dual-node eth_chainId/safe_block probes; with --confirm, initializes "
        "BlockchainScanState and sets TenantPaymentAccount.ingestion_enabled=True."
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
                "checks and live dual-node RPC probes in dry-run mode."
            ),
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        confirm = options["confirm"]

        try:
            result = enable_crypto_ingestion(tenant_id=tenant_id, confirm=confirm)
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant with ID {tenant_id} does not exist.")
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages))

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 60))
        self.stdout.write(
            self.style.MIGRATE_HEADING("PR 6 Crypto Ingestion Activation")
        )
        self.stdout.write(
            f"Tenant:               {result['tenant_name']} (ID: {result['tenant_id']})"
        )
        self.stdout.write(f"Active Address:       {result['active_address']}")
        self.stdout.write(f"BSC Chain ID:         {result['chain_id']}")
        self.stdout.write(f"Primary Safe Block:   {result['primary_safe_block']}")
        self.stdout.write(f"Secondary Safe Block: {result['secondary_safe_block']}")
        self.stdout.write(f"Agreed Safe Block:    {result['agreed_safe_block']}")
        self.stdout.write(f"Scan State Block:     {result['scan_state_block']}")
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 60))

        if not confirm:
            self.stdout.write(
                self.style.WARNING(
                    "[DRY RUN] Prerequisites and dual-node BSC RPC probes verified. "
                    "No database changes were written. Pass '--confirm' to initialize "
                    "BlockchainScanState and set ingestion_enabled=True."
                )
            )
            return

        if result["already_enabled"]:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Tenant {result['tenant_id']} crypto_usdt ingestion already enabled "
                    f"(ingestion_enabled=True, last_scanned_block={result['scan_state_block']}, "
                    f"ingestion_enabled_at={result['ingestion_enabled_at']})."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Enabled crypto_usdt ingestion for Tenant {result['tenant_id']} "
                    f"(ingestion_enabled=True, last_scanned_block={result['scan_state_block']}, "
                    f"ingestion_enabled_at={result['ingestion_enabled_at']})."
                )
            )
