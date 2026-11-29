from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from payments.models import PaymentAddress
from payments.services import (
    DEFAULT_RECEIVING_ADDRESS_PROVIDER,
    provision_tenant_receiving_address,
)


class Command(BaseCommand):
    help = (
        "Configures a tenant's BEP-20 USDT deposit receiving address. "
        "Activates immediately under the First Address Rule when no prior address exists; "
        "subsequent updates enter a 24-hour PENDING_ACTIVATION cooldown."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-id",
            type=int,
            required=True,
            help="Primary key of the target Tenant.",
        )
        parser.add_argument(
            "--address",
            type=str,
            required=True,
            help="BEP-20 wallet address (0x...; validated and normalized to EIP-55).",
        )
        parser.add_argument(
            "--provider",
            type=str,
            default=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
            help=f"Payment address provider (default: {DEFAULT_RECEIVING_ADDRESS_PROVIDER}).",
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        raw_address = options["address"]
        provider = (
            options["provider"] or ""
        ).strip() or DEFAULT_RECEIVING_ADDRESS_PROVIDER

        try:
            tenant = Tenant.objects.select_related("teacher_profile__user").get(
                pk=tenant_id
            )
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant with ID {tenant_id} does not exist.")

        try:
            address_obj = provision_tenant_receiving_address(
                tenant=tenant,
                raw_address=raw_address,
                provider=provider,
            )
        except ValidationError as exc:
            msg = exc.message if hasattr(exc, "message") else "; ".join(exc.messages)
            raise CommandError(msg)

        self.stdout.write("=" * 60)
        self.stdout.write(f"Tenant:       {tenant.name} (ID: {tenant.id})")
        self.stdout.write(f"Provider:     {address_obj.provider}")
        self.stdout.write(f"Address:      {address_obj.address}")
        self.stdout.write(f"Status:       {address_obj.status}")
        if address_obj.activates_at is not None:
            self.stdout.write(f"Activates At: {address_obj.activates_at.isoformat()}")
        self.stdout.write("=" * 60)

        if address_obj.status == PaymentAddress.Status.ACTIVE:
            self.stdout.write(
                self.style.SUCCESS(
                    "First Address Rule applied: receiving address is immediately ACTIVE."
                )
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    "Address scheduled as PENDING_ACTIVATION (24-hour cooldown); "
                    "security alert email queued."
                )
            )
