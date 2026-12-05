import io
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from accounts.tests.base import RoleTestCase
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt import (
    TRANSFER_TOPIC0,
    BscRpcClient,
    BscTransferVerifier,
    process_txid_verification,
    scan_finalized_blocks,
)
from payments.providers.crypto_usdt.rpc import (
    RequestsJsonRpcTransport,
    pad_topic_address,
)
from payments.services import create_topup_order
from payments.tests.test_crypto_settings import CRYPTO_SETTINGS_CASES
from wallet.models import Wallet
from wallet.tasks import reconcile_wallet_balances_task

PRIMARY_URL = "https://primary.bsc.example"
SECONDARY_URL = "https://secondary.bsc.example"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
ACTIVE_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
SENDER_ADDR = "0x1111111111111111111111111111111111111111"


class CryptoRolloutConfigAndRunbookTests(TestCase):
    def test_env_prod_example_contains_all_pr6_keys_and_auto_credit_disabled(self):
        env_path = Path(settings.BASE_DIR) / ".env.prod.example"
        content = env_path.read_text(encoding="utf-8")
        lines = {
            line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
            for line in content.splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        }

        for key, *_ in CRYPTO_SETTINGS_CASES:
            with self.subTest(env_key=key):
                self.assertIn(key, lines)

        self.assertEqual(lines["AUTO_CREDIT_ENABLED"], "False")

    def test_pr6_rollout_and_kill_switch_runbook_documents_required_procedures(self):
        runbook_path = (
            Path(settings.BASE_DIR)
            / "docs"
            / "runbooks"
            / "pr6-crypto-ingestion-rollout.md"
        )
        self.assertTrue(runbook_path.exists())
        text = runbook_path.read_text(encoding="utf-8")
        for required_snippet in (
            "AUTO_CREDIT_ENABLED=False",
            "enable_crypto_ingestion",
            "--confirm",
            "$20.00",
            "NEEDS_REVIEW",
            "verified_at",
            "Approve & Credit",
            "reconcile_wallet_balances",
            "AUTO_CREDIT_ENABLED=True",
            "ingestion_enabled=False",
            "Crypto Deposit Review Queue",
        ):
            with self.subTest(snippet=required_snippet):
                self.assertIn(required_snippet, text)


class CryptoDatabaseIntegrityAndSchemaCompatibilityTests(TestCase):
    VALID_ADDR = ACTIVE_ADDR

    def test_verify_database_integrity_and_pg_partial_constraints_compatible(self):
        teacher = User.objects.create_user(
            username="integrity_teacher",
            email="integrity_teacher@example.com",
            password="strong_password_123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        tenant = Tenant.objects.get(teacher_profile=teacher.teacher_profile)
        tenant.payments_enabled = True
        tenant.save(update_fields=["payments_enabled"])

        student = User.objects.create_user(
            username="integrity_student",
            email="integrity_student@example.com",
            password="strong_password_123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        PaymentAddress.objects.create(
            tenant=tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDR,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )
        TenantPaymentAccount.objects.create(
            tenant=tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
            config={"ingestion_enabled_at": timezone.now().isoformat()},
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
            last_scanned_block_time=timezone.now(),
        )
        order = Order.objects.create(
            tenant=tenant,
            student=student,
            amount=Decimal("20.00"),
            expires_at=timezone.now() + timedelta(hours=24),
            txid_attempt_count=2,
        )
        txhash = "0x" + "ab" * 32
        Payment.objects.create(
            tenant=tenant,
            order=order,
            claimed_by=student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:failed",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.FAILED,
        )
        Payment.objects.create(
            tenant=tenant,
            order=order,
            claimed_by=student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.NEEDS_REVIEW,
            reviewed_by=teacher,
            reviewed_at=timezone.now(),
        )
        Payment.objects.create(
            tenant=tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:1",
            txhash=txhash,
            log_index=1,
            gross_amount=Decimal("30.00"),
            net_amount=Decimal("30.00"),
            status=Payment.Status.NEEDS_REVIEW,
        )

        out = io.StringIO()
        call_command("verify_database_integrity", check_media=False, stdout=out)
        self.assertIn("Verification Summary: PASSED (0 errors", out.getvalue())

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE tablename = 'payments_payment'
                  AND indexname IN (
                      'unique_payment_active_txhash_pending',
                      'unique_payment_active_txhash_log_index'
                  )
                """)
            indexes = dict(cursor.fetchall())
            self.assertIn("unique_payment_active_txhash_pending", indexes)
            self.assertIn("unique_payment_active_txhash_log_index", indexes)
            self.assertIn("WHERE", indexes["unique_payment_active_txhash_pending"])
            self.assertIn("FAILED", indexes["unique_payment_active_txhash_pending"])

            cursor.execute("""
                SELECT conname
                FROM pg_constraint
                WHERE conname IN (
                    'payments_blockchainscanstate_pkey',
                    'wallet_settled_gte_reserved_plus_package'
                )
                """)
            constraints = {row[0] for row in cursor.fetchall()}
            self.assertEqual(
                constraints,
                {
                    "payments_blockchainscanstate_pkey",
                    "wallet_settled_gte_reserved_plus_package",
                },
            )


@override_settings(
    AUTO_CREDIT_ENABLED=False,
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_CHAIN_ID=56,
    BSC_MIN_CONFIRMATIONS=15,
    BSC_INITIAL_LOOKBACK_BLOCKS=200,
)
class ShadowTestRolloutAndKillSwitchTests(RoleTestCase):
    def setUp(self):
        super().setUp()
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

    def _rpc_transport(self, *, txhash: str, amount_str: str = "20.00"):
        tx_block = 50_000_000
        safe_block = 50_000_010
        latest_block = 50_000_030
        block_hash = "0x" + "cd" * 32
        raw_val = int(Decimal(amount_str) * (Decimal(10) ** 18))
        log = {
            "logIndex": "0x0",
            "address": USDT_CONTRACT,
            "topics": [
                TRANSFER_TOPIC0,
                pad_topic_address(SENDER_ADDR),
                pad_topic_address(ACTIVE_ADDR),
            ],
            "data": "0x" + f"{raw_val:064x}",
            "removed": False,
        }

        def transport(self_transport, url, payload, timeout):
            method = payload["method"]
            params = payload["params"]
            if method == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            if method == "eth_getBlockByNumber":
                tag = params[0]
                if tag == "finalized":
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {"number": hex(safe_block)},
                    }
                if tag == "latest":
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {"number": hex(latest_block)},
                    }
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "number": tag,
                        "hash": block_hash,
                        "timestamp": hex(int(timezone.now().timestamp()) + 5),
                    },
                }
            if method == "eth_getTransactionReceipt":
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "blockNumber": hex(tx_block),
                        "blockHash": block_hash,
                        "status": "0x1",
                        "logs": [log],
                    },
                }
            raise AssertionError(f"Unexpected RPC method: {method}")

        return transport

    def test_shadow_test_20_usd_and_emergency_kill_switch_workflow(self):
        txhash_1 = "0x" + "aa" * 32
        txhash_2 = "0x" + "bb" * 32
        transport = self._rpc_transport(txhash=txhash_1, amount_str="20.00")

        with patch.object(RequestsJsonRpcTransport, "__call__", transport):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                stdout=io.StringIO(),
            )
            self.assertFalse(BlockchainScanState.objects.exists())

            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )

        # Prior completed deposit so AUTO_CREDIT_ENABLED=False is the sole auto-credit gate
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id="bsc_usdt:prior-shadow:0",
            txhash="0x" + "01" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
            completed_at=timezone.now(),
        )

        # $20.00 shadow-test with AUTO_CREDIT_ENABLED=False
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("20.00"),
        )
        with patch("payments.tasks.safe_enqueue_txid_verification", return_value=False):
            submit_resp = self.student_client.post(
                reverse(
                    "wallet:student_topup_submit_txid",
                    kwargs={"order_id": order.id},
                ),
                {"txhash": txhash_1},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(submit_resp.status_code, 200)
        payment = Payment.objects.get(order=order, txhash=txhash_1)

        with patch.object(RequestsJsonRpcTransport, "__call__", transport):
            outcome = process_txid_verification(
                payment_id=payment.id,
                verifier=BscTransferVerifier(client=BscRpcClient()),
            )
        self.assertEqual(outcome.status_label, "needs_review")
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(
            payment.raw_metadata.get("review_reason"), "auto_credit_disabled"
        )
        self.assertTrue(payment.raw_metadata.get("verified_at"))
        self.assertFalse(
            Wallet.objects.filter(tenant=self.tenant, user=self.student_user).exists()
        )

        # 1-click teacher approval credits $20.00 with zero reconciliation drift
        approve_resp = self.teacher_client.post(
            reverse("payments:crypto_review_approve", args=[payment.id]),
            {},
        )
        self.assertEqual(approve_resp.status_code, 200)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student_user)
        self.assertEqual(wallet.settled_balance, Decimal("20.00"))
        self.assertEqual(reconcile_wallet_balances_task(), 0)

        # Create a second open NEEDS_REVIEW item, then trigger emergency kill-switch
        open_review_payment = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash_2}:0",
            txhash=txhash_2,
            log_index=0,
            gross_amount=Decimal("25.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={
                "review_reason": "unasserted",
                "unasserted": True,
                "verified_at": timezone.now().isoformat(),
            },
        )
        TenantPaymentAccount.objects.filter(
            tenant=self.tenant, provider="crypto_usdt"
        ).update(ingestion_enabled=False)

        # Sweeper halts immediately and makes zero RPC calls
        def _fail_if_called(*args, **kwargs):
            raise AssertionError("RPC transport must not be called after kill-switch")

        with patch.object(RequestsJsonRpcTransport, "__call__", _fail_if_called):
            self.assertEqual(scan_finalized_blocks(), 0)

        # New TXID submissions halt immediately
        order_2 = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        blocked_resp = self.student_client.post(
            reverse(
                "wallet:student_topup_submit_txid",
                kwargs={"order_id": order_2.id},
            ),
            {"txhash": "0x" + "cc" * 32},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(blocked_resp.status_code, 409)

        # Teacher Crypto Deposit Review Queue remains accessible & actionable
        finance_resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(finance_resp.status_code, 200)
        self.assertContains(finance_resp, txhash_2)

        assign_resp = self.teacher_client.post(
            reverse("payments:crypto_review_assign", args=[open_review_payment.id]),
            {"student": str(self.student_user.id)},
        )
        self.assertEqual(assign_resp.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("45.00"))
        self.assertEqual(reconcile_wallet_balances_task(), 0)
