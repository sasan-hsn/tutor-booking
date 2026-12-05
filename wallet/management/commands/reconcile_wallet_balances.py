from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from wallet.models import Wallet
from wallet.services import reconcile_wallet_balances


class Command(BaseCommand):
    help = (
        "Reconciles all active wallet cached balances against immutable LedgerEntry "
        "records and raises a CommandError if any drift is detected."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-id",
            type=int,
            default=None,
            help="Optional Tenant primary key to scope reconciliation.",
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        tenant = None

        if tenant_id is not None:
            try:
                tenant = Tenant.objects.get(pk=tenant_id)
            except Tenant.DoesNotExist:
                raise CommandError(f"Tenant with ID {tenant_id} does not exist.")

        wallets_qs = Wallet.objects.filter(user__is_active=True)
        if tenant is not None:
            wallets_qs = wallets_qs.filter(tenant=tenant)
        wallet_count = wallets_qs.count()

        discrepancies = reconcile_wallet_balances(tenant=tenant)

        self.stdout.write("=" * 60)
        self.stdout.write("Wallet Balance Reconciliation Report")
        if tenant is not None:
            self.stdout.write(f"Scope:          Tenant {tenant.name} (ID: {tenant.id})")
        else:
            self.stdout.write("Scope:          All active wallets")
        self.stdout.write(f"Wallets Checked:{wallet_count:>6}")
        self.stdout.write(f"Discrepancies:  {len(discrepancies):>6}")
        self.stdout.write("=" * 60)

        if discrepancies:
            for item in discrepancies:
                self.stdout.write(
                    self.style.ERROR(
                        f"  [DRIFT] Wallet {item['wallet_id']} "
                        f"(tenant={item['tenant_id']}, user={item['user_id']}, {item['currency']}): "
                        f"settled cached={item['cached_settled']} expected={item['expected_settled']} "
                        f"(delta={item['settled_discrepancy']}), "
                        f"reserved cached={item['cached_reserved']} expected={item['expected_reserved']} "
                        f"(delta={item['reserved_discrepancy']}), "
                        f"package cached={item['cached_package']} expected={item['expected_package']} "
                        f"(delta={item['package_discrepancy']}, contract={item['contract_package_total']}, "
                        f"booking_mismatches={len(item['package_booking_discrepancies'])})"
                    )
                )
            raise CommandError(
                f"Reconciliation failed with {len(discrepancies)} discrepancy(ies)."
            )

        self.stdout.write(
            self.style.SUCCESS(
                "Wallet Reconciliation PASSED: 0 discrepancies across "
                f"{wallet_count} active wallet(s)."
            )
        )
