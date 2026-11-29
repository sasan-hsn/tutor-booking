from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.services import deactivate_and_anonymize_user, format_validation_error


class Command(BaseCommand):
    help = (
        "Soft-deactivates a user account and anonymizes PII while preserving "
        "immutable financial audit records."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--user-id",
            type=int,
            required=True,
            help="Primary key of the user account to deactivate and anonymize.",
        )
        parser.add_argument(
            "--force-anonymize",
            action="store_true",
            default=False,
            help=(
                "Skip the interactive confirmation prompt and immediately run "
                "deactivation and PII anonymization."
            ),
        )

    def handle(self, *args, **options):
        user_id = options["user_id"]
        force_anonymize = options["force_anonymize"]
        UserModel = get_user_model()

        try:
            user = UserModel.objects.get(pk=user_id)
        except UserModel.DoesNotExist:
            raise CommandError(f"User with ID {user_id} does not exist.")

        if not force_anonymize:
            confirmation = input(
                f"Are you sure you want to deactivate and anonymize user #{user.pk}? "
                "This action is irreversible. [y/N]: "
            )
            if confirmation.strip().lower() not in ("y", "yes"):
                self.stdout.write("Deactivation cancelled.")
                return

        try:
            deactivate_and_anonymize_user(user)
        except ValidationError as exc:
            raise CommandError(format_validation_error(exc))

        self.stdout.write(
            self.style.SUCCESS(
                f"Successfully deactivated and anonymized user #{user.pk}."
            )
        )
