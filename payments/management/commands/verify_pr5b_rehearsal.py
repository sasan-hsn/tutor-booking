from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.models import Tenant
from booking.models import Booking
from payments.models import PaymentAddress, Payout
from payments.services import DEFAULT_RECEIVING_ADDRESS_PROVIDER
from wallet.models import Wallet
from wallet.services import reconcile_wallet_balances

User = get_user_model()
ZERO = Decimal("0.00")


class Command(BaseCommand):
    help = (
        "Strictly read-only PR 5B rehearsal verification: confirms the tenant has an "
        "ACTIVE PaymentAddress, the test student wallet has $0.00 available and $0.00 "
        "reserved with zero open booking/payout holds, and reconcile_wallet_balances "
        "reports zero drift."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant-id",
            type=int,
            required=True,
            help="Primary key of the target Tenant.",
        )
        parser.add_argument(
            "--student-email",
            type=str,
            required=True,
            help="Email address of the test student account used in the rehearsal.",
        )

    def handle(self, *args, **options):
        tenant_id = options["tenant_id"]
        student_email = (options["student_email"] or "").strip()

        try:
            tenant = Tenant.objects.select_related("teacher_profile__user").get(
                pk=tenant_id
            )
        except Tenant.DoesNotExist:
            raise CommandError(f"Tenant with ID {tenant_id} does not exist.")

        if not student_email:
            raise CommandError("--student-email cannot be empty.")

        student = User.objects.filter(email__iexact=student_email).first()
        if student is None:
            raise CommandError(
                f"Student user with email {student_email!r} does not exist."
            )

        errors: list[str] = []

        self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))
        self.stdout.write(self.style.MIGRATE_HEADING("PR 5B Rehearsal Verification"))
        self.stdout.write(f"Tenant:  {tenant.name} (ID: {tenant.id})")
        self.stdout.write(f"Student: {student.email} (ID: {student.id})")
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))

        self._check_active_payment_address(tenant, errors)
        self._check_student_wallet_zero_balance(tenant, student, errors)
        self._check_zero_open_holds(tenant, student, errors)
        self._check_reconciliation_zero_drift(tenant, errors)

        self._render_summary(errors)

    def _record_error(self, errors: list[str], msg: str) -> None:
        errors.append(msg)
        self.stdout.write(self.style.ERROR(f"  [FAIL] {msg}"))

    def _check_active_payment_address(self, tenant: Tenant, errors: list[str]) -> None:
        self.stdout.write("\n[1/4] Active Teacher PaymentAddress")
        active_addr = (
            PaymentAddress.objects.filter(
                tenant=tenant,
                provider=DEFAULT_RECEIVING_ADDRESS_PROVIDER,
                status=PaymentAddress.Status.ACTIVE,
            )
            .order_by("id")
            .first()
        )
        if active_addr is None:
            self._record_error(
                errors,
                f"Tenant {tenant.id} has no ACTIVE {DEFAULT_RECEIVING_ADDRESS_PROVIDER} PaymentAddress.",
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"  [OK] Active {active_addr.provider} address: {active_addr.address}"
            )
        )

    def _check_student_wallet_zero_balance(
        self, tenant: Tenant, student, errors: list[str]
    ) -> None:
        self.stdout.write("\n[2/4] Test Student Wallet Clean State ($0.00)")
        wallet = Wallet.objects.filter(
            tenant=tenant,
            user=student,
            currency=tenant.default_currency,
        ).first()
        if wallet is None:
            self._record_error(
                errors,
                f"No {tenant.default_currency} Wallet found for student {student.email} on tenant {tenant.id}.",
            )
            return

        self.stdout.write(
            f"  Wallet #{wallet.id}: settled=${wallet.settled_balance:.2f}, "
            f"reserved=${wallet.reserved_balance:.2f}, "
            f"available=${wallet.available_balance:.2f}"
        )
        if wallet.available_balance != ZERO or wallet.reserved_balance != ZERO:
            self._record_error(
                errors,
                f"Expected wallet #{wallet.id} available=${ZERO:.2f} and reserved=${ZERO:.2f}; "
                f"found available=${wallet.available_balance:.2f}, reserved=${wallet.reserved_balance:.2f}.",
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    f"  [OK] Wallet #{wallet.id} has available=${ZERO:.2f} and reserved=${ZERO:.2f}."
                )
            )

    def _check_zero_open_holds(
        self, tenant: Tenant, student, errors: list[str]
    ) -> None:
        self.stdout.write("\n[3/4] Zero Open Booking & Payout Holds")
        open_booking_holds = Booking.objects.filter(
            student=student,
            teacher=tenant.teacher_profile,
            payment_status=Booking.PaymentStatus.RESERVED,
        ).count()
        open_payout_holds = Payout.objects.filter(
            tenant=tenant,
            student=student,
            status__in=[
                Payout.Status.PENDING_CONFIRMATION,
                Payout.Status.REQUESTED,
                Payout.Status.PROCESSING,
            ],
        ).count()

        if open_booking_holds > 0:
            self._record_error(
                errors,
                f"Found {open_booking_holds} open booking hold(s) (payment_status='RESERVED') "
                f"for {student.email}.",
            )
        if open_payout_holds > 0:
            self._record_error(
                errors,
                f"Found {open_payout_holds} open payout(s) (PENDING_CONFIRMATION/REQUESTED/PROCESSING) "
                f"for {student.email}.",
            )
        if open_booking_holds == 0 and open_payout_holds == 0:
            self.stdout.write(
                self.style.SUCCESS(
                    "  [OK] Zero open booking holds and zero open payout holds."
                )
            )

    def _check_reconciliation_zero_drift(
        self, tenant: Tenant, errors: list[str]
    ) -> None:
        self.stdout.write("\n[4/4] Wallet Balance Mathematical Reconciliation")
        discrepancies = reconcile_wallet_balances(tenant=tenant)
        if discrepancies:
            for item in discrepancies:
                self._record_error(
                    errors,
                    f"Reconciliation drift on Wallet #{item['wallet_id']}: "
                    f"settled_delta={item['settled_discrepancy']}, "
                    f"reserved_delta={item['reserved_discrepancy']}.",
                )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "  [OK] reconcile_wallet_balances reported 0 discrepancies."
                )
            )

    def _render_summary(self, errors: list[str]) -> None:
        self.stdout.write(self.style.MIGRATE_HEADING("\n" + "=" * 56))
        if errors:
            self.stdout.write(
                self.style.ERROR(
                    f"PR 5B Rehearsal Verification Summary: FAILED ({len(errors)} error(s))"
                )
            )
            for err in errors:
                self.stdout.write(self.style.ERROR(f"  - {err}"))
            self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))
            raise CommandError(
                f"PR 5B rehearsal verification failed ({len(errors)} error(s))."
            )

        self.stdout.write(
            self.style.SUCCESS(
                "PR 5B Rehearsal Verification Summary: PASSED (0 errors)"
            )
        )
        self.stdout.write(self.style.MIGRATE_HEADING("=" * 56))
