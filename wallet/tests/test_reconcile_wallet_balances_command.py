from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from accounts.models import Tenant, User
from wallet.models import Wallet
from wallet.services import credit_wallet, get_or_create_wallet


class ReconcileWalletBalancesCommandTests(TestCase):
    def setUp(self):
        self.teacher_1 = User.objects.create_user(
            username="teacher_reconcile_1",
            email="teacher_reconcile_1@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        self.tenant_1 = Tenant.objects.get(
            teacher_profile=self.teacher_1.teacher_profile
        )
        self.student_1 = User.objects.create_user(
            username="student_reconcile_1",
            email="student_reconcile_1@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )
        self.wallet_1 = get_or_create_wallet(self.tenant_1, self.student_1)
        credit_wallet(
            tenant=self.tenant_1,
            wallet=self.wallet_1,
            amount=Decimal("20.00"),
            idempotency_key="reconcile-cmd-credit-1",
            reference_id="reconcile_cmd_ref_1",
            description="Seed credit 1",
        )

        self.teacher_2 = User.objects.create_user(
            username="teacher_reconcile_2",
            email="teacher_reconcile_2@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        self.tenant_2 = Tenant.objects.get(
            teacher_profile=self.teacher_2.teacher_profile
        )
        self.student_2 = User.objects.create_user(
            username="student_reconcile_2",
            email="student_reconcile_2@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )
        self.wallet_2 = get_or_create_wallet(self.tenant_2, self.student_2)

    def test_clean_wallets_pass_with_zero_discrepancies(self):
        out = StringIO()
        call_command("reconcile_wallet_balances", stdout=out)
        output = out.getvalue()

        self.assertIn("0 discrepancies", output.lower())
        self.assertIn("passed", output.lower())

    def test_drift_detected_raises_command_error_with_diagnostics(self):
        Wallet.objects.filter(pk=self.wallet_1.pk).update(
            settled_balance=Decimal("99.00")
        )

        out = StringIO()
        with self.assertRaises(CommandError) as ctx:
            call_command("reconcile_wallet_balances", stdout=out)

        output = out.getvalue()
        self.assertIn(f"Wallet {self.wallet_1.id}", output)
        self.assertIn("1 discrepancy", str(ctx.exception).lower())

    def test_tenant_id_scopes_reconciliation_to_target_tenant(self):
        Wallet.objects.filter(pk=self.wallet_2.pk).update(
            settled_balance=Decimal("50.00")
        )

        out = StringIO()
        call_command(
            "reconcile_wallet_balances",
            tenant_id=self.tenant_1.id,
            stdout=out,
        )
        self.assertIn("passed", out.getvalue().lower())

        with self.assertRaises(CommandError):
            call_command(
                "reconcile_wallet_balances",
                tenant_id=self.tenant_2.id,
                stdout=StringIO(),
            )

    def test_nonexistent_tenant_id_raises_command_error(self):
        with self.assertRaises(CommandError) as ctx:
            call_command("reconcile_wallet_balances", tenant_id=999999)
        self.assertIn("does not exist", str(ctx.exception).lower())
