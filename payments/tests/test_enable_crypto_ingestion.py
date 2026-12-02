import io
from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from payments.models import BlockchainScanState, PaymentAddress, TenantPaymentAccount
from payments.providers.crypto_usdt.rpc import (
    BscRpcTransportError,
    RequestsJsonRpcTransport,
)

PRIMARY_URL = "https://primary.bsc.example"
SECONDARY_URL = "https://secondary.bsc.example"
VALID_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"


def _make_probe_transport(
    *,
    primary_chain_id: int = 56,
    secondary_chain_id: int = 56,
    primary_latest: int = 50_000_020,
    primary_finalized: int | None = 50_000_000,
    secondary_latest: int = 50_000_025,
    secondary_finalized: int | None = 50_000_002,
    secondary_exc: Exception | None = None,
):
    calls: list[tuple[str, str]] = []

    def fake_call(self_transport, url, payload, timeout):
        method = payload["method"]
        params = payload["params"]
        calls.append((url, method))
        if url == SECONDARY_URL and secondary_exc is not None:
            raise secondary_exc
        is_primary = url == PRIMARY_URL
        chain_id = primary_chain_id if is_primary else secondary_chain_id
        latest = primary_latest if is_primary else secondary_latest
        finalized = primary_finalized if is_primary else secondary_finalized

        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": hex(chain_id)}
        if method == "eth_getBlockByNumber":
            tag = params[0]
            if tag == "finalized":
                result = {"number": hex(finalized)} if finalized is not None else None
            elif tag == "latest":
                result = {"number": hex(latest)}
            else:
                result = None
            return {"jsonrpc": "2.0", "id": payload["id"], "result": result}
        raise AssertionError(f"Unexpected RPC method: {method}")

    return fake_call, calls


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_CHAIN_ID=56,
    BSC_MIN_CONFIRMATIONS=15,
    BSC_INITIAL_LOOKBACK_BLOCKS=200,
)
class EnableCryptoIngestionCommandTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="crypto_enable_teacher",
            email="crypto_enable_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(
            teacher_profile=self.teacher_user.teacher_profile
        )
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=VALID_ADDR,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now(),
        )

    def test_dry_run_probes_both_nodes_and_makes_zero_db_writes(self):
        fake_call, calls = _make_probe_transport()
        out = io.StringIO()

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            call_command(
                "enable_crypto_ingestion", tenant_id=self.tenant.id, stdout=out
            )

        output = out.getvalue()
        self.assertIn("DRY RUN", output)
        self.assertFalse(
            BlockchainScanState.objects.filter(provider="crypto_usdt").exists()
        )
        self.assertFalse(
            TenantPaymentAccount.objects.filter(
                tenant=self.tenant, provider="crypto_usdt"
            ).exists()
        )
        probed_urls = {url for url, _ in calls}
        self.assertEqual(probed_urls, {PRIMARY_URL, SECONDARY_URL})

    def test_confirm_initializes_scan_state_and_enables_tenant_account(self):
        # Primary safe_block = min(50_000_000, 50_000_020 - 15) = 50_000_000
        # Secondary safe_block = min(50_000_002, 50_000_025 - 15) = 50_000_002
        # Agreed safe_block = 50_000_000 -> initial = 50_000_000 - 200 = 49_999_800
        fake_call, _ = _make_probe_transport()
        out = io.StringIO()

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=out,
            )

        scan_state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(scan_state.last_scanned_block, 49_999_800)

        account = TenantPaymentAccount.objects.get(
            tenant=self.tenant, provider="crypto_usdt"
        )
        self.assertTrue(account.ingestion_enabled)
        self.assertTrue(account.config.get("ingestion_enabled_at"))
        self.assertIn("Enabled crypto_usdt ingestion", out.getvalue())

    def test_confirm_rerun_is_idempotent_and_preserves_timestamp_and_scan_cursor(self):
        initial_call, _ = _make_probe_transport(
            primary_latest=50_000_020,
            primary_finalized=50_000_000,
        )
        with patch.object(RequestsJsonRpcTransport, "__call__", initial_call):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )

        account = TenantPaymentAccount.objects.get(
            tenant=self.tenant, provider="crypto_usdt"
        )
        first_enabled_at = account.config["ingestion_enabled_at"]

        # Simulate sweeper advancing last_scanned_block and chain progressing
        BlockchainScanState.objects.filter(provider="crypto_usdt").update(
            last_scanned_block=50_000_500
        )
        later_call, _ = _make_probe_transport(
            primary_latest=50_001_020,
            primary_finalized=50_001_000,
            secondary_latest=50_001_025,
            secondary_finalized=50_001_002,
        )
        out = io.StringIO()
        with patch.object(RequestsJsonRpcTransport, "__call__", later_call):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=out,
            )

        scan_state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(scan_state.last_scanned_block, 50_000_500)
        account.refresh_from_db()
        self.assertTrue(account.ingestion_enabled)
        self.assertEqual(account.config["ingestion_enabled_at"], first_enabled_at)
        self.assertIn("already enabled", out.getvalue())

    def test_confirm_initializes_existing_zero_block_scan_state_and_clamps_to_zero(
        self,
    ):
        BlockchainScanState.objects.create(provider="crypto_usdt", last_scanned_block=0)
        fake_call, _ = _make_probe_transport(
            primary_latest=120,
            primary_finalized=100,
            secondary_latest=130,
            secondary_finalized=110,
        )
        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )

        scan_state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(scan_state.last_scanned_block, 0)

        # Now update safe block above lookback while last_scanned_block == 0 -> initializes
        higher_call, _ = _make_probe_transport(
            primary_latest=500,
            primary_finalized=450,
            secondary_latest=510,
            secondary_finalized=460,
        )
        with patch.object(RequestsJsonRpcTransport, "__call__", higher_call):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                confirm=True,
                stdout=io.StringIO(),
            )
        scan_state.refresh_from_db()
        self.assertEqual(scan_state.last_scanned_block, 250)

    def test_fails_when_tenant_payments_disabled(self):
        self.tenant.payments_enabled = False
        self.tenant.save(update_fields=["payments_enabled"])
        fake_call, _ = _make_probe_transport()

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("payments_enabled", str(ctx.exception))
        self.assertFalse(BlockchainScanState.objects.exists())

    def test_fails_when_no_active_crypto_payment_address(self):
        self.active_address.status = PaymentAddress.Status.RETIRED
        self.active_address.retired_at = timezone.now() - timedelta(minutes=5)
        self.active_address.save(update_fields=["status", "retired_at"])
        fake_call, _ = _make_probe_transport()

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("PaymentAddress", str(ctx.exception))
        self.assertFalse(TenantPaymentAccount.objects.exists())

    @override_settings(
        BSC_RPC_PRIMARY_URL=PRIMARY_URL,
        BSC_RPC_SECONDARY_URL=f"{PRIMARY_URL}/",
    )
    def test_fails_when_primary_and_secondary_rpc_urls_are_identical(self):
        fake_call, calls = _make_probe_transport()

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("distinct", str(ctx.exception).lower())
        self.assertEqual(calls, [])
        self.assertFalse(BlockchainScanState.objects.exists())

    @override_settings(BSC_RPC_PRIMARY_URL=PRIMARY_URL, BSC_RPC_SECONDARY_URL="")
    def test_fails_when_rpc_url_is_empty(self):
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "enable_crypto_ingestion",
                tenant_id=self.tenant.id,
                stdout=io.StringIO(),
            )
        self.assertIn("BSC_RPC_SECONDARY_URL", str(ctx.exception))

    def test_fails_when_eth_chain_id_is_not_56(self):
        fake_call, _ = _make_probe_transport(secondary_chain_id=97)

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("chainId", str(ctx.exception))
        self.assertFalse(BlockchainScanState.objects.exists())
        self.assertFalse(TenantPaymentAccount.objects.exists())

    def test_fails_when_secondary_rpc_probe_raises_transport_error(self):
        fake_call, _ = _make_probe_transport(
            secondary_exc=BscRpcTransportError("connection refused")
        )

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("connection refused", str(ctx.exception))
        self.assertFalse(BlockchainScanState.objects.exists())

    @override_settings(BSC_CHAIN_ID=97)
    def test_fails_when_bsc_chain_id_setting_is_not_56(self):
        fake_call, calls = _make_probe_transport(
            primary_chain_id=97, secondary_chain_id=97
        )

        with patch.object(RequestsJsonRpcTransport, "__call__", fake_call):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    "enable_crypto_ingestion",
                    tenant_id=self.tenant.id,
                    confirm=True,
                    stdout=io.StringIO(),
                )
        self.assertIn("56", str(ctx.exception))
        self.assertEqual(calls, [])
        self.assertFalse(BlockchainScanState.objects.exists())

    def test_fails_when_tenant_missing(self):
        with self.assertRaises(CommandError):
            call_command(
                "enable_crypto_ingestion",
                tenant_id=999999,
                stdout=io.StringIO(),
            )
