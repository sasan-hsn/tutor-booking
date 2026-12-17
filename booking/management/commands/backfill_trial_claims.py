from django.conf import settings
from django.core.management.base import BaseCommand

from booking.services import backfill_trial_claims


class Command(BaseCommand):
    help = (
        "Idempotently backfill TrialClaim rows and booking links for historical "
        "Trial bookings using the active TRIAL_CLAIM_HMAC_KEY."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Compute and report backfill counts inside a rolled-back transaction.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        if not (getattr(settings, "TRIAL_CLAIM_HMAC_KEY", "") or "").strip():
            self.stderr.write(
                self.style.WARNING(
                    "TRIAL_CLAIM_HMAC_KEY is not set; using SECRET_KEY-derived fallback. "
                    "In production, configure TRIAL_CLAIM_HMAC_KEY before backfilling."
                )
            )

        counts = backfill_trial_claims(dry_run=dry_run)
        prefix = "[DRY RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}TrialClaim backfill complete: "
                f"scanned={counts['scanned']}, "
                f"created_claims={counts['created_claims']}, "
                f"updated_claims={counts['updated_claims']}, "
                f"linked_bookings={counts['linked_bookings']}, "
                f"skipped_settled={counts['skipped_settled']}, "
                f"skipped_missing_email={counts['skipped_missing_email']}, "
                f"skipped_missing_tenant={counts['skipped_missing_tenant']}."
            )
        )
