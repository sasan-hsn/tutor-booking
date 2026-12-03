import logging
import threading
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from django.conf import settings
from django.core import mail
from django.db import connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from notifications.models import Notification
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscRpcTransportError,
    pad_topic_address,
)
from payments.services import create_topup_order, process_manual_topup
from wallet.models import LedgerEntry, Wallet
from wallet.tests.sentry_helpers import install_sentry_capture

PRIMARY_URL = "https://primary.bsc.local"
SECONDARY_URL = "https://secondary.bsc.local"
READ_FALLBACK_URL = "https://fallback.bsc.local"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
SENDER_ADDR = "0x1111111111111111111111111111111111111111"
BLOCK_HASH = "0x" + "cd" * 32
DIVERGENT_BLOCK_HASH = "0x" + "ef" * 32

ACTIVE_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
PENDING_ADDR = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"
RETIRED_RECENT_ADDR = "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB"
RETIRED_OLD_ADDR = "0xD1220A0cf47c7B9Be7A2E6BA89F429762e7b9aDb"
ORDER_PENDING_ADDR = "0x3333333333333333333333333333333333333333"
ORDER_EXPIRED_GRACE_ADDR = "0x4444444444444444444444444444444444444444"
ORDER_EXPIRED_OLD_ADDR = "0x5555555555555555555555555555555555555555"
ORDER_COMPLETED_ADDR = "0x6666666666666666666666666666666666666666"
DISABLED_TENANT_ADDR = "0x7777777777777777777777777777777777777777"
MANUAL_PROVIDER_ADDR = "0x8888888888888888888888888888888888888888"


class BlockSweeperBeatScheduleTests(SimpleTestCase):
    def test_scan_finalized_blocks_task_registered_every_60_seconds(self):
        schedule = getattr(settings, "CELERY_BEAT_SCHEDULE", {})
        matching = [
            entry
            for entry in schedule.values()
            if entry.get("task") == "payments.tasks.scan_finalized_blocks_task"
        ]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["schedule"], 60.0)


class ScanFinalizedBlocksTaskTests(TestCase):
    def test_scan_finalized_blocks_task_returns_zero_when_no_tenant_enabled(self):
        from payments.tasks import scan_finalized_blocks_task

        result = scan_finalized_blocks_task()
        self.assertEqual(result, 0)


@override_settings(ORDER_GRACE_HOURS=24)
class GetMonitoredAddressesTests(TestCase):
    def setUp(self):
        self.teacher_enabled = User.objects.create_user(
            username="sweeper_teacher_enabled",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_enabled@example.com",
        )
        self.tenant_enabled = Tenant.objects.get(
            teacher_profile=self.teacher_enabled.teacher_profile
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant_enabled,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )

        self.teacher_disabled = User.objects.create_user(
            username="sweeper_teacher_disabled",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_disabled@example.com",
        )
        self.tenant_disabled = Tenant.objects.get(
            teacher_profile=self.teacher_disabled.teacher_profile
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant_disabled,
            provider="crypto_usdt",
            ingestion_enabled=False,
        )

        self.student = User.objects.create_user(
            username="sweeper_student",
            password="testpassword",
            role=User.Role.STUDENT,
            email="sweeper_student@example.com",
        )

    def test_collects_union_strictly_for_ingestion_enabled_tenants(self):
        from payments.providers.crypto_usdt.services import get_monitored_addresses

        now = timezone.now()

        # Enabled tenant addresses
        PaymentAddress.objects.create(
            tenant=self.tenant_enabled,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant_enabled,
            provider="crypto_usdt",
            address=PENDING_ADDR,
            status=PaymentAddress.Status.PENDING_ACTIVATION,
            activates_at=now + timedelta(hours=12),
        )
        PaymentAddress.objects.create(
            tenant=self.tenant_enabled,
            provider="crypto_usdt",
            address=RETIRED_RECENT_ADDR,
            status=PaymentAddress.Status.RETIRED,
            retired_at=now - timedelta(days=29, hours=23),
        )
        # Retired > 30 days ago: excluded
        PaymentAddress.objects.create(
            tenant=self.tenant_enabled,
            provider="crypto_usdt",
            address=RETIRED_OLD_ADDR,
            status=PaymentAddress.Status.RETIRED,
            retired_at=now - timedelta(days=30, minutes=5),
        )
        # Non-crypto_usdt provider on enabled tenant: excluded
        PaymentAddress.objects.create(
            tenant=self.tenant_enabled,
            provider="manual",
            address=MANUAL_PROVIDER_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )

        # Order snapshots on enabled tenant
        Order.objects.create(
            tenant=self.tenant_enabled,
            student=self.student,
            amount=Decimal("25.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "receiving_address": ORDER_PENDING_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=10),
        )
        Order.objects.create(
            tenant=self.tenant_enabled,
            student=self.student,
            amount=Decimal("30.00"),
            status=Order.Status.EXPIRED,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "address": ORDER_EXPIRED_GRACE_ADDR.lower(),
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now - timedelta(hours=23),
        )
        # Expired past ORDER_GRACE_HOURS: excluded
        Order.objects.create(
            tenant=self.tenant_enabled,
            student=self.student,
            amount=Decimal("35.00"),
            status=Order.Status.EXPIRED,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "receiving_address": ORDER_EXPIRED_OLD_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now - timedelta(hours=25),
        )
        # Completed order: excluded
        Order.objects.create(
            tenant=self.tenant_enabled,
            student=self.student,
            amount=Decimal("40.00"),
            status=Order.Status.COMPLETED,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "receiving_address": ORDER_COMPLETED_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=5),
        )

        # Disabled tenant active address & pending order: excluded
        PaymentAddress.objects.create(
            tenant=self.tenant_disabled,
            provider="crypto_usdt",
            address=DISABLED_TENANT_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        Order.objects.create(
            tenant=self.tenant_disabled,
            student=self.student,
            amount=Decimal("25.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "receiving_address": DISABLED_TENANT_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=10),
        )

        monitored = get_monitored_addresses(now=now)
        self.assertEqual(
            monitored,
            {
                ACTIVE_ADDR,
                PENDING_ADDR,
                RETIRED_RECENT_ADDR,
                ORDER_PENDING_ADDR,
                ORDER_EXPIRED_GRACE_ADDR,
            },
        )


def _encode_uint256(value: int) -> str:
    return "0x" + f"{value:064x}"


def _usdt_raw(usd_str: str) -> int:
    return int(Decimal(usd_str) * (Decimal(10) ** 18))


def _make_usdt_log(
    *,
    txhash: str,
    block_number: int,
    log_index: int = 0,
    to_addr: str = ACTIVE_ADDR,
    raw_uint256: int | None = None,
    amount_str: str = "25.00",
) -> dict:
    amount_int = raw_uint256 if raw_uint256 is not None else _usdt_raw(amount_str)
    return {
        "transactionHash": txhash,
        "blockNumber": hex(block_number),
        "logIndex": hex(log_index),
        "address": USDT_CONTRACT,
        "topics": [
            TRANSFER_TOPIC0,
            pad_topic_address(SENDER_ADDR),
            pad_topic_address(to_addr),
        ],
        "data": _encode_uint256(amount_int),
        "removed": False,
    }


def _build_sweeper_rpc_transport(
    *,
    safe_block: int = 50_000_500,
    block_timestamps: dict[int, int] | None = None,
    logs_handler=None,
    receipts: dict[str, dict | None] | None = None,
    divergent_txhashes: set[str] | None = None,
    primary_getlogs_exc: Exception | None = None,
    on_call=None,
):
    calls: list[tuple[str, str, list]] = []
    default_ts = int(timezone.now().timestamp())

    def transport(self_transport, url, payload, timeout):
        method = payload["method"]
        params = payload["params"]
        calls.append((url, method, params))
        if on_call is not None:
            on_call(url, method, params)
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
                    "result": {"number": hex(safe_block + 20)},
                }
            block_num = int(tag, 16)
            ts = (
                block_timestamps[block_num]
                if block_timestamps and block_num in block_timestamps
                else default_ts
            )
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "number": tag,
                    "hash": BLOCK_HASH,
                    "timestamp": hex(ts),
                },
            }
        if method == "eth_getLogs":
            if url == PRIMARY_URL and primary_getlogs_exc is not None:
                raise primary_getlogs_exc
            if logs_handler is not None:
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": logs_handler(url, params[0]),
                }
            return {"jsonrpc": "2.0", "id": payload["id"], "result": []}
        if method == "eth_getTransactionReceipt":
            txh = params[0].lower()
            receipt = receipts.get(txh) if receipts is not None else None
            if receipt is None:
                return {"jsonrpc": "2.0", "id": payload["id"], "result": None}
            copy_receipt = dict(receipt)
            if (
                divergent_txhashes
                and txh in divergent_txhashes
                and url == SECONDARY_URL
            ):
                copy_receipt["blockHash"] = DIVERGENT_BLOCK_HASH
            return {"jsonrpc": "2.0", "id": payload["id"], "result": copy_receipt}
        raise AssertionError(f"Unexpected RPC method: {method}")

    return transport, calls


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_SCAN_LEASE_SECONDS=90,
)
class SweeperLeaseLockingTests(TransactionTestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="sweeper_lease_teacher",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_lease_teacher@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_active_lease_prevents_concurrent_sweep_and_makes_zero_rpc_calls(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        locked_until = timezone.now() + timedelta(seconds=60)
        state = BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
            locked_until=locked_until,
        )
        transport, calls = _build_sweeper_rpc_transport()

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            result = scan_finalized_blocks()

        self.assertEqual(result, 0)
        self.assertEqual(calls, [])
        state.refresh_from_db()
        self.assertEqual(state.locked_until, locked_until)

    def test_lease_commits_before_http_without_holding_row_lock_and_clears_after(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_490,
        )
        observations: list[tuple[bool, int]] = []

        def inspect_from_second_thread(url, method, params):
            if observations or method != "eth_getLogs":
                return
            exc_box: list[BaseException] = []

            def worker():
                try:
                    with transaction.atomic():
                        row = BlockchainScanState.objects.select_for_update(
                            nowait=True
                        ).get(provider="crypto_usdt")
                        has_lease = (
                            row.locked_until is not None
                            and row.locked_until > timezone.now()
                        )
                    concurrent_result = scan_finalized_blocks()
                    observations.append((has_lease, concurrent_result))
                except BaseException as exc:  # pragma: no cover
                    exc_box.append(exc)
                finally:
                    connections.close_all()

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(timeout=5)
            if exc_box:
                raise exc_box[0]

        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_500,
            on_call=inspect_from_second_thread,
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks()

        self.assertEqual(observations, [(True, 0)])
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertIsNone(state.locked_until)

    def test_lease_released_cleanly_in_finally_on_exception(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        state = BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )

        def failing_transport(self_transport, url, payload, timeout):
            raise RuntimeError("Unexpected RPC client crash")

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=failing_transport,
        ):
            with self.assertRaises(RuntimeError):
                scan_finalized_blocks()

        state.refresh_from_db()
        self.assertIsNone(state.locked_until)


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_INITIAL_LOOKBACK_BLOCKS=200,
    BSC_SCAN_CHUNK_SIZE=500,
    BSC_SCAN_MIN_CHUNK_SIZE=10,
    BSC_SCAN_MAX_DURATION_SECONDS=45,
)
class SweeperColdStartAndChunkingTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="sweeper_chunk_teacher",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_chunk_teacher@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_cold_start_initializes_at_safe_block_minus_lookback_and_records_block_time(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        block_ts = int((timezone.now() - timedelta(seconds=30)).timestamp())
        transport, calls = _build_sweeper_rpc_transport(
            safe_block=50_000_500,
            block_timestamps={50_000_500: block_ts},
        )

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks()

        get_logs_calls = [c for c in calls if c[1] == "eth_getLogs"]
        self.assertEqual(len(get_logs_calls), 1)
        log_filter = get_logs_calls[0][2][0]
        # Cold start initializes last_scanned_block = 50_000_500 - 200 = 50_000_300,
        # so scanning begins at 50_000_301 (never block 0).
        self.assertEqual(int(log_filter["fromBlock"], 16), 50_000_301)
        self.assertEqual(int(log_filter["toBlock"], 16), 50_000_500)
        self.assertEqual(
            log_filter["topics"],
            [TRANSFER_TOPIC0, None, [pad_topic_address(ACTIVE_ADDR)]],
        )

        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_500)
        self.assertEqual(
            state.last_scanned_block_time,
            datetime.fromtimestamp(block_ts, tz=dt_timezone.utc),
        )
        self.assertEqual(state.consecutive_failures, 0)
        self.assertEqual(state.last_error, "")

    def test_cold_start_clamps_to_zero_when_safe_block_below_lookback(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        transport, calls = _build_sweeper_rpc_transport(safe_block=50)
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks()

        get_logs_calls = [c for c in calls if c[1] == "eth_getLogs"]
        self.assertEqual(len(get_logs_calls), 1)
        log_filter = get_logs_calls[0][2][0]
        self.assertEqual(int(log_filter["fromBlock"], 16), 1)
        self.assertEqual(int(log_filter["toBlock"], 16), 50)
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50)

    def test_multi_chunk_persists_per_chunk_checkpoints_and_respects_max_duration(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )
        chunk_1_ts = int((timezone.now() - timedelta(minutes=2)).timestamp())
        chunk_3_ts = int((timezone.now() - timedelta(seconds=15)).timestamp())
        transport, calls = _build_sweeper_rpc_transport(
            safe_block=50_001_200,
            block_timestamps={
                50_000_500: chunk_1_ts,
                50_001_200: chunk_3_ts,
            },
        )

        monotonic_values = iter([100.0, 105.0, 146.0])
        with (
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
            patch(
                "payments.providers.crypto_usdt.sweeper.monotonic",
                side_effect=lambda: next(monotonic_values, 200.0),
            ),
        ):
            scan_finalized_blocks()

        first_pass_logs = [c[2][0] for c in calls if c[1] == "eth_getLogs"]
        self.assertEqual(len(first_pass_logs), 1)
        self.assertEqual(int(first_pass_logs[0]["fromBlock"], 16), 50_000_001)
        self.assertEqual(int(first_pass_logs[0]["toBlock"], 16), 50_000_500)

        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_500)
        self.assertEqual(
            state.last_scanned_block_time,
            datetime.fromtimestamp(chunk_1_ts, tz=dt_timezone.utc),
        )

        # Next sweep resumes from 50_000_501 and completes remaining chunks
        calls.clear()
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks()

        second_pass_logs = [c[2][0] for c in calls if c[1] == "eth_getLogs"]
        self.assertEqual(
            [
                (int(f["fromBlock"], 16), int(f["toBlock"], 16))
                for f in second_pass_logs
            ],
            [(50_000_501, 50_001_000), (50_001_001, 50_001_200)],
        )
        state.refresh_from_db()
        self.assertEqual(state.last_scanned_block, 50_001_200)
        self.assertEqual(
            state.last_scanned_block_time,
            datetime.fromtimestamp(chunk_3_ts, tz=dt_timezone.utc),
        )

    def test_chunk_checkpoint_survives_error_on_subsequent_chunk(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )

        def fail_second_chunk(url, filter_obj):
            if int(filter_obj["fromBlock"], 16) > 50_000_500:
                raise BscRpcTransportError("Node timeout on chunk 2")
            return []

        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_001_000,
            logs_handler=fail_second_chunk,
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks()

        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_500)
        self.assertEqual(state.consecutive_failures, 1)
        self.assertIn("timeout", state.last_error.lower())

    def test_adaptive_chunk_halving_reduces_from_500_down_to_floor_10(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )
        attempted_spans: list[int] = []

        def range_limited_transport(self_transport, url, payload, timeout):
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
                        "result": {"number": hex(50_000_520)},
                    }
                if tag == "latest":
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {"number": hex(50_000_540)},
                    }
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "number": tag,
                        "hash": "0x" + "aa" * 32,
                        "timestamp": hex(int(timezone.now().timestamp())),
                    },
                }
            if method == "eth_getLogs":
                f = params[0]
                span = int(f["toBlock"], 16) - int(f["fromBlock"], 16) + 1
                if url == PRIMARY_URL:
                    attempted_spans.append(span)
                if span > 10:
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "error": {
                            "code": -32005,
                            "message": "limit exceeded: block range too wide",
                        },
                    }
                return {"jsonrpc": "2.0", "id": payload["id"], "result": []}
            raise AssertionError(f"Unexpected method: {method}")

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=range_limited_transport,
        ):
            scan_finalized_blocks()

        self.assertEqual(attempted_spans[:7], [500, 250, 125, 62, 31, 15, 10])
        self.assertTrue(all(s >= 10 for s in attempted_spans))
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_520)
        self.assertEqual(state.consecutive_failures, 0)

    def test_adaptive_chunk_halving_records_failure_below_floor(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )
        attempted_spans: list[int] = []

        def always_range_error(self_transport, url, payload, timeout):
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
                        "result": {"number": hex(50_000_050)},
                    }
                if tag == "latest":
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {"number": hex(50_000_070)},
                    }
                return {"jsonrpc": "2.0", "id": payload["id"], "result": None}
            if method == "eth_getLogs":
                f = params[0]
                span = int(f["toBlock"], 16) - int(f["fromBlock"], 16) + 1
                if url == PRIMARY_URL:
                    attempted_spans.append(span)
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "error": {
                        "code": -32005,
                        "message": "limit exceeded: block range too wide",
                    },
                }
            raise AssertionError(f"Unexpected method: {method}")

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=always_range_error,
        ):
            scan_finalized_blocks()

        self.assertEqual(attempted_spans, [50, 25, 12, 10])
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_000)
        self.assertEqual(state.consecutive_failures, 1)
        self.assertIn("block range", state.last_error.lower())


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_RPC_READ_FALLBACK_URL=READ_FALLBACK_URL,
    AUTO_CREDIT_ENABLED=True,
    DUST_THRESHOLD=Decimal("1.00"),
)
class SweeperCandidateProcessingTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="sweeper_cand_teacher",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_cand_teacher@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.student_a = User.objects.create_user(
            username="sweeper_student_a",
            password="testpassword",
            role=User.Role.STUDENT,
            email="sweeper_student_a@example.com",
        )
        self.student_b = User.objects.create_user(
            username="sweeper_student_b",
            password="testpassword",
            role=User.Role.STUDENT,
            email="sweeper_student_b@example.com",
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )

    def test_ignores_dust_below_threshold_with_logging_and_no_payment_rows(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        txhash = "0x" + "11" * 32
        dust_log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_010,
            log_index=0,
            raw_uint256=999_999_999_999_999_999,  # 0.999999... -> 0.99
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_010),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [dust_log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [dust_log],
            receipts=receipts,
        )

        mail.outbox.clear()
        with (
            self.captureOnCommitCallbacks(execute=True),
            self.assertLogs(
                "payments.providers.crypto_usdt.sweeper", level=logging.INFO
            ) as logs,
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 0)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("dust", "\n".join(logs.output).lower())
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_020)

    def test_captures_unasserted_deposit_without_guessing_student_and_notifies_teacher(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        now = timezone.now()
        # Two students both have open $25.00 orders: sweeper MUST NOT guess ownership.
        order_a = Order.objects.create(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={"receiving_address": ACTIVE_ADDR},
            idempotency_key=f"ord_a_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=12),
        )
        order_b = Order.objects.create(
            tenant=self.tenant,
            student=self.student_b,
            amount=Decimal("25.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={"receiving_address": ACTIVE_ADDR},
            idempotency_key=f"ord_b_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=12),
        )

        txhash = "0x" + "22" * 32
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_010,
            log_index=3,
            amount_str="25.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_010),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                50_000_015: int((timezone.now() + timedelta(seconds=10)).timestamp())
            },
            logs_handler=lambda url, f: [log],
            receipts=receipts,
        )

        mail.outbox.clear()
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 1)
        payment = Payment.objects.get(txhash=txhash, log_index=3)
        self.assertEqual(payment.tenant_id, self.tenant.id)
        self.assertIsNone(payment.order)
        self.assertIsNone(payment.claimed_by)
        self.assertEqual(payment.provider, "crypto_usdt")
        self.assertEqual(payment.external_id, f"bsc_usdt:{txhash}:3")
        self.assertEqual(payment.gross_amount, Decimal("25.00"))
        self.assertEqual(payment.net_amount, Decimal("25.00"))
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertTrue(payment.raw_metadata.get("unasserted"))
        self.assertIsNotNone(payment.raw_metadata.get("verified_at"))
        self.assertIs(payment.raw_metadata.get("retired_address_deposit"), False)
        self.assertEqual(payment.raw_metadata.get("review_reason"), "unasserted")

        # Orders and wallets untouched
        order_a.refresh_from_db()
        order_b.refresh_from_db()
        self.assertEqual(order_a.status, Order.Status.PENDING)
        self.assertEqual(order_b.status, Order.Status.PENDING)
        self.assertEqual(Wallet.objects.count(), 0)
        self.assertEqual(LedgerEntry.objects.count(), 0)

        # Teacher is NOT immediately notified while inside the grace period
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )
        self.assertEqual(len(mail.outbox), 0)

        # Once the grace period elapses, teacher is notified once
        idle_transport, _ = _build_sweeper_rpc_transport(safe_block=50_000_020)
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=idle_transport,
            ),
        ):
            scan_finalized_blocks(now=timezone.now() + timedelta(minutes=11))

        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher.email])

    def test_captures_retired_address_deposit_within_30_days_with_retired_flag(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        now = timezone.now()
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=RETIRED_RECENT_ADDR,
            status=PaymentAddress.Status.RETIRED,
            retired_at=now - timedelta(days=5),
        )
        txhash = "0x" + "33" * 32
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_012,
            log_index=1,
            to_addr=RETIRED_RECENT_ADDR,
            amount_str="15.50",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_012),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                50_000_015: int((timezone.now() + timedelta(seconds=10)).timestamp())
            },
            logs_handler=lambda url, f: [log],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 1)
        payment = Payment.objects.get(txhash=txhash, log_index=1)
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertTrue(payment.raw_metadata.get("unasserted"))
        self.assertIs(payment.raw_metadata.get("retired_address_deposit"), True)
        self.assertEqual(payment.raw_metadata.get("review_reason"), "retired_address")
        self.assertEqual(payment.net_amount, Decimal("15.50"))

    def test_batch_multi_log_captures_qualifying_logs_and_ignores_dust_log(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        txhash = "0x" + "44" * 32
        log_dust = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=0,
            amount_str="0.50",
        )
        log_valid_1 = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=2,
            amount_str="22.00",
        )
        log_valid_2 = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=5,
            amount_str="33.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_dust, log_valid_1, log_valid_2],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log_dust, log_valid_1, log_valid_2],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 2)
        self.assertFalse(Payment.objects.filter(txhash=txhash, log_index=0).exists())
        p2 = Payment.objects.get(txhash=txhash, log_index=2)
        p5 = Payment.objects.get(txhash=txhash, log_index=5)
        self.assertEqual(p2.net_amount, Decimal("22.00"))
        self.assertEqual(p5.net_amount, Decimal("33.00"))
        self.assertEqual(p2.raw_metadata.get("review_reason"), "multiple_transfers")
        self.assertEqual(p5.raw_metadata.get("review_reason"), "multiple_transfers")

    def test_divergent_receipt_does_not_create_payment_or_advance_block_cursor(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        txhash = "0x" + "55" * 32
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=0,
            amount_str="25.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log],
            receipts=receipts,
            divergent_txhashes={txhash},
        )

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 0)
        self.assertEqual(Payment.objects.count(), 0)
        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.last_scanned_block, 50_000_000)
        self.assertEqual(state.consecutive_failures, 1)

    def test_rejected_suppression_skips_log_index_null_log_index_and_manual_replay(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        tx_rejected_log = "0x" + "61" * 32
        tx_rejected_null = "0x" + "62" * 32
        tx_manual = "0x" + "63" * 32

        # 1. REJECTED with specific log_index=2 (sibling log_index=5 should still capture)
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_rejected_log}:2",
            txhash=tx_rejected_log,
            log_index=2,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.REJECTED,
            raw_metadata={"rejection_reason": "Returned off-platform"},
        )
        # 2. REJECTED with log_index IS NULL (e.g. rejected rpc_verification_pending)
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_rejected_null}:pending:abc",
            txhash=tx_rejected_null,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.REJECTED,
            raw_metadata={"rejection_reason": "Not confirmed"},
        )
        # 3. Phase 1 manual payment matching tx_manual
        process_manual_topup(
            tenant=self.tenant,
            student=self.student_b,
            amount=Decimal("30.00"),
            reference_id=tx_manual,
            admin_user=self.teacher,
        )

        log_rej_2 = _make_usdt_log(
            txhash=tx_rejected_log,
            block_number=50_000_010,
            log_index=2,
            amount_str="20.00",
        )
        log_rej_5 = _make_usdt_log(
            txhash=tx_rejected_log,
            block_number=50_000_010,
            log_index=5,
            amount_str="25.00",
        )
        log_null = _make_usdt_log(
            txhash=tx_rejected_null,
            block_number=50_000_011,
            log_index=0,
            amount_str="20.00",
        )
        log_manual = _make_usdt_log(
            txhash=tx_manual, block_number=50_000_012, log_index=0, amount_str="30.00"
        )
        receipts = {
            tx_rejected_log: {
                "blockNumber": hex(50_000_010),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_rej_2, log_rej_5],
            },
            tx_rejected_null: {
                "blockNumber": hex(50_000_011),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_null],
            },
            tx_manual: {
                "blockNumber": hex(50_000_012),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_manual],
            },
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log_rej_2, log_rej_5, log_null, log_manual],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 1)
        # Sibling log_index=5 captured; rejected (log_index=2), rejected (log_index=None), and manual skipped
        self.assertTrue(
            Payment.objects.filter(
                txhash=tx_rejected_log,
                log_index=5,
                status=Payment.Status.NEEDS_REVIEW,
            ).exists()
        )
        self.assertEqual(
            Payment.objects.filter(txhash=tx_rejected_log, log_index=2).count(), 1
        )
        self.assertEqual(
            Payment.objects.filter(txhash=tx_rejected_log, log_index=2).first().status,
            Payment.Status.REJECTED,
        )
        self.assertEqual(Payment.objects.filter(txhash=tx_rejected_null).count(), 1)
        self.assertEqual(
            Payment.objects.filter(txhash=tx_manual, provider="crypto_usdt").count(), 0
        )

    def test_in_flight_pending_verification_routes_through_verifier_without_duplicate(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        # Prior completed crypto deposit so student_a passes first-deposit gate
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id="bsc_usdt:0x" + "01" * 32 + ":0",
            txhash="0x" + "01" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.COMPLETED,
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "71" * 32
        pending_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:{uuid.uuid4().hex}",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )

        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=0,
            amount_str="25.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                50_000_015: int((timezone.now() + timedelta(seconds=10)).timestamp())
            },
            logs_handler=lambda url, f: [log],
            receipts=receipts,
        )

        mail.outbox.clear()
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 1)
        self.assertEqual(Payment.objects.filter(txhash=txhash).count(), 1)
        pending_payment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(pending_payment.status, Payment.Status.COMPLETED)
        self.assertEqual(pending_payment.log_index, 0)
        self.assertEqual(pending_payment.net_amount, Decimal("25.00"))
        self.assertEqual(order.status, Order.Status.COMPLETED)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student_a)
        self.assertEqual(wallet.settled_balance, Decimal("25.00"))

    def test_log_discovery_fails_over_to_secondary_and_verifies_2_of_2_receipt(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        txhash = "0x" + "72" * 32
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=1,
            amount_str="25.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log],
            receipts=receipts,
            primary_getlogs_exc=BscRpcTransportError("Primary getLogs 429"),
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 1)
        self.assertTrue(
            Payment.objects.filter(
                txhash=txhash,
                log_index=1,
                status=Payment.Status.NEEDS_REVIEW,
            ).exists()
        )

    def test_needs_review_with_null_log_index_suppresses_duplicate_capture_for_tenant(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        # Tenant B is a separate enabled tenant on the same platform.
        teacher_b = User.objects.create_user(
            username="sweeper_cand_teacher_b_nr",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_cand_teacher_b_nr@example.com",
        )
        tenant_b = Tenant.objects.get(teacher_profile=teacher_b.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=tenant_b,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        tenant_b_addr = "0x9999999999999999999999999999999999999999"
        PaymentAddress.objects.create(
            tenant=tenant_b,
            provider="crypto_usdt",
            address=tenant_b_addr,
            status=PaymentAddress.Status.ACTIVE,
        )

        # Single-tenant NEEDS_REVIEW with log_index=None (e.g. rpc_verification_pending)
        tx_single = "0x" + "73" * 32
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_single}:pending:escalated",
            txhash=tx_single,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={"review_reason": "rpc_verification_pending"},
        )
        log_single = _make_usdt_log(
            txhash=tx_single,
            block_number=50_000_015,
            log_index=0,
            to_addr=ACTIVE_ADDR,
            amount_str="25.00",
        )

        # Batch tx: Tenant A has NEEDS_REVIEW(log_index=None) while Tenant B receives log_index=1
        tx_batch = "0x" + "74" * 32
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_batch}:wrong_token",
            txhash=tx_batch,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={"review_reason": "wrong_token"},
        )
        log_batch_a = _make_usdt_log(
            txhash=tx_batch,
            block_number=50_000_016,
            log_index=0,
            to_addr=ACTIVE_ADDR,
            amount_str="25.00",
        )
        log_batch_b = _make_usdt_log(
            txhash=tx_batch,
            block_number=50_000_016,
            log_index=1,
            to_addr=tenant_b_addr,
            amount_str="40.00",
        )

        receipts = {
            tx_single: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_single],
            },
            tx_batch: {
                "blockNumber": hex(50_000_016),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_batch_a, log_batch_b],
            },
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log_single, log_batch_a, log_batch_b],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        # Only Tenant B's log_index=1 in tx_batch should be captured; Tenant A gets 0 duplicates.
        self.assertEqual(captured_count, 1)
        self.assertEqual(Payment.objects.filter(txhash=tx_single).count(), 1)
        self.assertEqual(
            Payment.objects.filter(txhash=tx_batch, tenant=self.tenant).count(), 1
        )
        self.assertTrue(
            Payment.objects.filter(
                txhash=tx_batch,
                tenant=tenant_b,
                log_index=1,
                status=Payment.Status.NEEDS_REVIEW,
                gross_amount=Decimal("40.00"),
            ).exists()
        )

    def test_completed_with_null_log_index_suppresses_duplicate_capture_for_tenant(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        txhash = "0x" + "75" * 32
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:manual_override",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            status=Payment.Status.COMPLETED,
            raw_metadata={"manual_override": True},
        )
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=0,
            to_addr=ACTIVE_ADDR,
            amount_str="25.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            logs_handler=lambda url, f: [log],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        self.assertEqual(captured_count, 0)
        self.assertEqual(Payment.objects.filter(txhash=txhash).count(), 1)
        self.assertEqual(
            Payment.objects.get(txhash=txhash).status,
            Payment.Status.COMPLETED,
        )

    def test_batch_tx_with_pending_verification_still_captures_other_tenant_unasserted_transfer(
        self,
    ):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        # Prior completed crypto deposit so student_a passes first-deposit gate
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id="bsc_usdt:0x" + "02" * 32 + ":0",
            txhash="0x" + "02" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.COMPLETED,
        )
        order_a = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
        )

        # Tenant B setup (ingestion_enabled=True, distinct receiving address)
        teacher_b = User.objects.create_user(
            username="sweeper_cand_teacher_b_batch",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_cand_teacher_b_batch@example.com",
        )
        tenant_b = Tenant.objects.get(teacher_profile=teacher_b.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=tenant_b,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        tenant_b_addr = "0x9999999999999999999999999999999999999999"
        PaymentAddress.objects.create(
            tenant=tenant_b,
            provider="crypto_usdt",
            address=tenant_b_addr,
            status=PaymentAddress.Status.ACTIVE,
        )

        txhash = "0x" + "76" * 32
        pending_a = Payment.objects.create(
            tenant=self.tenant,
            order=order_a,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:{uuid.uuid4().hex}",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )

        log_a = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=0,
            to_addr=ACTIVE_ADDR,
            amount_str="25.00",
        )
        log_b = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_015,
            log_index=1,
            to_addr=tenant_b_addr,
            amount_str="40.00",
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_015),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log_a, log_b],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                50_000_015: int((timezone.now() + timedelta(seconds=10)).timestamp())
            },
            logs_handler=lambda url, f: [log_a, log_b],
            receipts=receipts,
        )

        mail.outbox.clear()
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            captured_count = scan_finalized_blocks()

        # Both Tenant A's resolved PENDING_VERIFICATION and Tenant B's unasserted transfer are processed.
        self.assertEqual(captured_count, 2)
        self.assertEqual(Payment.objects.filter(txhash=txhash).count(), 2)

        pending_a.refresh_from_db()
        order_a.refresh_from_db()
        self.assertEqual(pending_a.status, Payment.Status.COMPLETED)
        self.assertEqual(pending_a.log_index, 0)
        self.assertEqual(pending_a.net_amount, Decimal("25.00"))
        self.assertEqual(order_a.status, Order.Status.COMPLETED)

        unasserted_b = Payment.objects.get(txhash=txhash, tenant=tenant_b)
        self.assertEqual(unasserted_b.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(unasserted_b.log_index, 1)
        self.assertEqual(unasserted_b.net_amount, Decimal("40.00"))
        self.assertIsNone(unasserted_b.order)
        self.assertIsNone(unasserted_b.claimed_by)
        self.assertTrue(unasserted_b.raw_metadata.get("unasserted"))


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    BSC_SCAN_FAILURE_ALERT_THRESHOLD=5,
    BSC_SCAN_LAG_ALERT_MINUTES=15,
    TXID_MISSING_FAIL_MINUTES=10,
    TXID_RPC_OUTAGE_ESCALATION_MINUTES=60,
    AUTO_CREDIT_ENABLED=True,
)
class SweeperStuckRecoveryAndAlertsTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="sweeper_rec_teacher",
            password="testpassword",
            role=User.Role.TEACHER,
            email="sweeper_rec_teacher@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.student = User.objects.create_user(
            username="sweeper_rec_student",
            password="testpassword",
            role=User.Role.STUDENT,
            email="sweeper_rec_student@example.com",
        )
        # Prior completed deposit so student is eligible for auto-credit
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id="bsc_usdt:0x" + "02" * 32 + ":0",
            txhash="0x" + "02" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.COMPLETED,
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
            last_scanned_block_time=timezone.now() - timedelta(minutes=1),
        )

    def test_stuck_payment_recovery_picks_up_older_than_30s_and_ignores_fresh(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        now = timezone.now()
        order_stuck = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        tx_stuck = "0x" + "81" * 32
        p_stuck = Payment.objects.create(
            tenant=self.tenant,
            order=order_stuck,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_stuck}:pending:1",
            txhash=tx_stuck,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        Payment.objects.filter(pk=p_stuck.pk).update(
            created_at=now - timedelta(seconds=45)
        )

        # Fresh <= 30s payment must NOT be touched by stuck-payment recovery
        order_fresh = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("30.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={"receiving_address": ACTIVE_ADDR},
            idempotency_key=f"fresh_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=12),
        )
        tx_fresh = "0x" + "82" * 32
        p_fresh = Payment.objects.create(
            tenant=self.tenant,
            order=order_fresh,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_fresh}:pending:2",
            txhash=tx_fresh,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        Payment.objects.filter(pk=p_fresh.pk).update(
            created_at=now - timedelta(seconds=10)
        )

        # Missing > 10m payment must transition to FAILED(tx_not_found_on_bsc)
        order_missing = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("35.00"),
            status=Order.Status.PENDING,
            payment_instructions_snapshot={"receiving_address": ACTIVE_ADDR},
            idempotency_key=f"missing_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=12),
        )
        tx_missing = "0x" + "83" * 32
        p_missing = Payment.objects.create(
            tenant=self.tenant,
            order=order_missing,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_missing}:pending:3",
            txhash=tx_missing,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        Payment.objects.filter(pk=p_missing.pk).update(
            created_at=now - timedelta(minutes=11)
        )

        # Non-crypto provider payment must be ignored
        p_manual = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_pending_test",
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        Payment.objects.filter(pk=p_manual.pk).update(
            created_at=now - timedelta(minutes=5)
        )

        # tx_stuck happened in an earlier block (not returned by eth_getLogs)
        stuck_log = _make_usdt_log(
            txhash=tx_stuck,
            block_number=49_999_990,
            log_index=0,
            amount_str="25.00",
        )
        receipts = {
            tx_stuck: {
                "blockNumber": hex(49_999_990),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [stuck_log],
            },
            tx_missing: None,
        }
        transport, calls = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                49_999_990: int((now + timedelta(seconds=10)).timestamp()),
                50_000_020: int(now.timestamp()),
            },
            logs_handler=lambda url, f: [],
            receipts=receipts,
        )

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            scan_finalized_blocks()

        p_stuck.refresh_from_db()
        p_fresh.refresh_from_db()
        p_missing.refresh_from_db()
        p_manual.refresh_from_db()

        self.assertEqual(p_stuck.status, Payment.Status.COMPLETED)
        self.assertEqual(p_fresh.status, Payment.Status.PENDING_VERIFICATION)
        self.assertEqual(p_missing.status, Payment.Status.FAILED)
        self.assertEqual(
            p_missing.raw_metadata.get("failure_reason"),
            "tx_not_found_on_bsc",
        )
        self.assertEqual(p_manual.status, Payment.Status.PENDING_VERIFICATION)
        fresh_receipt_calls = [
            c
            for c in calls
            if c[1] == "eth_getTransactionReceipt" and c[2][0].lower() == tx_fresh
        ]
        self.assertEqual(fresh_receipt_calls, [])

    def test_stuck_payment_recovery_escalates_over_60m_even_during_rpc_outage(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        now = timezone.now()
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "84" * 32
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:outage",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        Payment.objects.filter(pk=payment.pk).update(
            created_at=now - timedelta(minutes=61)
        )

        def outage_transport(self_transport, url, payload, timeout):
            raise BscRpcTransportError("All nodes unreachable")

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=outage_transport,
            ),
        ):
            scan_finalized_blocks()

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(
            payment.raw_metadata.get("review_reason"),
            "rpc_verification_pending",
        )
        self.assertIsNone(payment.raw_metadata.get("verified_at"))

    def test_consecutive_failures_emits_sentry_error_at_5_and_resets_on_recovery(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        captured = install_sentry_capture(self)

        def outage_transport(self_transport, url, payload, timeout):
            raise BscRpcTransportError("Primary & Secondary 503")

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=outage_transport,
        ):
            for expected_failures in range(1, 5):
                scan_finalized_blocks()
                state = BlockchainScanState.objects.get(provider="crypto_usdt")
                self.assertEqual(state.consecutive_failures, expected_failures)
                self.assertIn("503", state.last_error)
            self.assertEqual(captured, [])

            # 5th consecutive failure crosses threshold -> emits Sentry error alert
            scan_finalized_blocks()

        state = BlockchainScanState.objects.get(provider="crypto_usdt")
        self.assertEqual(state.consecutive_failures, 5)
        self.assertEqual(len(captured), 1)
        event = captured[0]
        self.assertEqual(event.get("level"), "error")
        self.assertEqual(event["tags"]["provider"], "crypto_usdt")
        self.assertEqual(event["tags"]["consecutive_failures"], "5")
        self.assertIn("503", event["contexts"]["blockchain_scan"]["last_error"])

        # Recovery resets consecutive_failures and clears last_error
        healthy_transport, _ = _build_sweeper_rpc_transport(safe_block=50_000_020)
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=healthy_transport,
        ):
            scan_finalized_blocks()

        state.refresh_from_db()
        self.assertEqual(state.consecutive_failures, 0)
        self.assertEqual(state.last_error, "")
        self.assertEqual(state.last_scanned_block, 50_000_020)
        self.assertEqual(len(captured), 1)

    def test_blockchain_scan_lag_over_15_minutes_emits_sentry_error_alert(self):
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        captured = install_sentry_capture(self)
        now = timezone.now()
        BlockchainScanState.objects.filter(provider="crypto_usdt").update(
            last_scanned_block=50_000_000,
            last_scanned_block_time=now - timedelta(minutes=16),
        )

        # Case 1: RPC up, but finalized chain height has not moved past 50_000_000
        transport, _ = _build_sweeper_rpc_transport(safe_block=50_000_000)
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks(now=now)

        self.assertEqual(len(captured), 1)
        event = captured[0]
        self.assertEqual(event.get("level"), "error")
        self.assertEqual(event["tags"]["alert_type"], "BlockchainScanLag")
        msg = event.get("logentry", {}).get("message", "") or str(event)
        self.assertIn("BlockchainScanLag", msg)

        # Case 2: Lag <= 15 minutes does NOT emit lag alert
        captured.clear()
        BlockchainScanState.objects.filter(provider="crypto_usdt").update(
            last_scanned_block_time=now - timedelta(minutes=14),
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            scan_finalized_blocks(now=now)
        self.assertEqual(captured, [])

    def test_block_timestamp_failover_and_module_reexports(self):
        from payments.eip55 import to_eip55_address
        from payments.providers.crypto_usdt import (
            get_monitored_addresses as pkg_get_monitored_addresses,
        )
        from payments.providers.crypto_usdt import (
            scan_finalized_blocks as pkg_scan_finalized_blocks,
        )
        from payments.providers.crypto_usdt.rpc import BscRpcClient
        from payments.providers.crypto_usdt.services import (
            get_monitored_addresses as svc_get_monitored_addresses,
        )
        from payments.providers.crypto_usdt.services import (
            scan_finalized_blocks as svc_scan_finalized_blocks,
        )
        from payments.providers.crypto_usdt.sweeper import (
            get_monitored_addresses,
            scan_finalized_blocks,
        )

        self.assertIs(pkg_get_monitored_addresses, get_monitored_addresses)
        self.assertIs(svc_get_monitored_addresses, get_monitored_addresses)
        self.assertIs(pkg_scan_finalized_blocks, scan_finalized_blocks)
        self.assertIs(svc_scan_finalized_blocks, scan_finalized_blocks)

        self.assertEqual(to_eip55_address(ACTIVE_ADDR.lower()), ACTIVE_ADDR)
        self.assertEqual(to_eip55_address(ACTIVE_ADDR[2:].lower()), ACTIVE_ADDR)
        with self.assertRaises(ValueError):
            to_eip55_address("0x1234")

        fallback_ts = 1_750_000_123
        calls: list[str] = []

        def transport(self_transport, url, payload, timeout):
            method = payload["method"]
            if method == "eth_chainId":
                return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
            if method == "eth_getBlockByNumber":
                calls.append(url)
                if url in (PRIMARY_URL, SECONDARY_URL):
                    raise BscRpcTransportError(f"{url} down")
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "number": payload["params"][0],
                        "timestamp": hex(fallback_ts),
                    },
                }
            raise AssertionError(f"Unexpected method: {method}")

        client = BscRpcClient(
            primary_url=PRIMARY_URL,
            secondary_url=SECONDARY_URL,
            read_fallback_url=READ_FALLBACK_URL,
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            resolved = client.get_block_timestamp(50_000_020)

        self.assertEqual(calls, [PRIMARY_URL, SECONDARY_URL, READ_FALLBACK_URL])
        self.assertEqual(
            resolved,
            datetime.fromtimestamp(fallback_ts, tz=dt_timezone.utc),
        )


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    AUTO_CREDIT_ENABLED=True,
    UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES=10,
)
class UnassertedDepositGracePeriodAndNotificationResolutionTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(
            username="grace_teacher",
            password="testpassword",
            role=User.Role.TEACHER,
            email="grace_teacher@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.student = User.objects.create_user(
            username="grace_student",
            password="testpassword",
            role=User.Role.STUDENT,
            email="grace_student@example.com",
        )
        # Prior completed crypto deposit so student passes first-deposit auto-credit gate
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id="bsc_usdt:0x" + "09" * 32 + ":0",
            txhash="0x" + "09" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.COMPLETED,
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
            last_scanned_block_time=timezone.now() - timedelta(minutes=1),
        )

    def _sweep_unasserted_deposit(
        self,
        *,
        txhash: str,
        amount_str: str = "25.00",
        block_time: datetime | None = None,
        sweep_now: datetime | None = None,
    ) -> Payment:
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        resolved_block_time = block_time or (timezone.now() + timedelta(seconds=5))
        log = _make_usdt_log(
            txhash=txhash,
            block_number=50_000_010,
            log_index=0,
            amount_str=amount_str,
        )
        receipts = {
            txhash: {
                "blockNumber": hex(50_000_010),
                "blockHash": BLOCK_HASH,
                "status": "0x1",
                "logs": [log],
            }
        }
        transport, _ = _build_sweeper_rpc_transport(
            safe_block=50_000_020,
            block_timestamps={
                50_000_010: int(resolved_block_time.timestamp()),
                50_000_020: int(resolved_block_time.timestamp()),
            },
            logs_handler=lambda url, f: [log],
            receipts=receipts,
        )
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            scan_finalized_blocks(now=sweep_now)
        return Payment.objects.get(txhash=txhash, log_index=0)

    def _run_sweeper_at(self, run_now: datetime) -> int:
        from payments.providers.crypto_usdt.services import scan_finalized_blocks

        transport, _ = _build_sweeper_rpc_transport(safe_block=50_000_020)
        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=transport,
            ),
        ):
            return scan_finalized_blocks(now=run_now)

    def test_sweeper_ingests_unasserted_deposit_with_no_immediate_teacher_alert(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "a1" * 32
        mail.outbox.clear()

        payment = self._sweep_unasserted_deposit(
            txhash=txhash,
            block_time=order.created_at + timedelta(seconds=10),
        )

        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertTrue(payment.raw_metadata.get("unasserted"))
        self.assertIsNone(payment.raw_metadata.get("unasserted_alert_sent_at"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )
        self.assertEqual(len(mail.outbox), 0)

    def test_student_submits_txid_within_grace_period_auto_credits_with_zero_teacher_warnings(
        self,
    ):
        from payments.providers.crypto_usdt.services import submit_txid_for_order

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "a2" * 32
        mail.outbox.clear()

        payment = self._sweep_unasserted_deposit(
            txhash=txhash,
            block_time=order.created_at + timedelta(seconds=10),
        )

        # Still within grace period at +5 minutes: no teacher alert
        self._run_sweeper_at(payment.created_at + timedelta(minutes=5))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )

        # Student submits TXID within grace period -> binds & auto-credits
        with self.captureOnCommitCallbacks(execute=True):
            res = submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=txhash,
            )

        self.assertTrue(res.bound_unasserted)
        self.assertEqual(res.payment.status, Payment.Status.COMPLETED)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)

        # Subsequent sweeper runs well past 10 minutes must never fire a warning alert
        self._run_sweeper_at(payment.created_at + timedelta(minutes=20))

        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )
        # Only student credited email was sent; zero teacher Needs Review emails
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])

    def test_unasserted_deposit_past_grace_period_alerts_teacher_once_idempotently(
        self,
    ):
        txhash = "0x" + "a3" * 32
        mail.outbox.clear()

        payment = self._sweep_unasserted_deposit(txhash=txhash)

        # Before grace period (9m59s): zero alerts
        alerted_early = self._run_sweeper_at(
            payment.created_at + timedelta(minutes=9, seconds=59)
        )
        self.assertEqual(alerted_early, 0)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )
        self.assertEqual(len(mail.outbox), 0)

        # After grace period (10m01s): fires exactly once
        alerted_due = self._run_sweeper_at(
            payment.created_at + timedelta(minutes=10, seconds=1)
        )
        self.assertEqual(alerted_due, 1)
        payment.refresh_from_db()
        self.assertIsNotNone(payment.raw_metadata.get("unasserted_alert_sent_at"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher.email])

        # Subsequent sweeps stay idempotent (0 additional notifications or emails)
        alerted_repeat = self._run_sweeper_at(
            payment.created_at + timedelta(minutes=15)
        )
        self.assertEqual(alerted_repeat, 0)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_alerted_unasserted_deposit_claimed_and_credited_marks_stale_notification_read(
        self,
    ):
        from payments.providers.crypto_usdt.services import submit_txid_for_order

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "a4" * 32
        mail.outbox.clear()

        payment = self._sweep_unasserted_deposit(
            txhash=txhash,
            block_time=order.created_at + timedelta(seconds=10),
        )

        # Grace period elapses -> teacher receives unread warning notification
        self._run_sweeper_at(payment.created_at + timedelta(minutes=11))
        stale_notif = Notification.objects.get(
            recipient=self.teacher,
            event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            metadata__payment_id=payment.id,
        )
        self.assertFalse(stale_notif.is_read)
        self.assertIsNone(stale_notif.read_at)

        # Student later submits TXID -> deposit binds & auto-credits -> notification marked read
        with patch("notifications.services.get_channel_layer") as mock_get_layer:
            mock_layer = mock_get_layer.return_value
            mock_layer.group_send = AsyncMock()
            with self.captureOnCommitCallbacks(execute=True):
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student,
                    order=order,
                    raw_txhash=txhash,
                )

        self.assertEqual(res.payment.status, Payment.Status.COMPLETED)
        stale_notif.refresh_from_db()
        self.assertTrue(stale_notif.is_read)
        self.assertIsNotNone(stale_notif.read_at)
        ws_payloads = [call.args[1] for call in mock_layer.group_send.call_args_list]
        self.assertTrue(
            any(
                p.get("type") == "notification_read"
                and stale_notif.id in p.get("notification_ids", [])
                for p in ws_payloads
            ),
            f"Expected notification_read WS payload for notif #{stale_notif.id}, got {ws_payloads}",
        )

    def test_unasserted_deposit_claimed_within_grace_that_still_needs_review_notifies_teacher(
        self,
    ):
        from payments.providers.crypto_usdt.services import submit_txid_for_order

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("30.00"),
        )
        txhash = "0x" + "a5" * 32
        mail.outbox.clear()

        # Student underpaid ($25.00 vs $30.00 order) -> cannot auto-credit
        payment = self._sweep_unasserted_deposit(
            txhash=txhash,
            amount_str="25.00",
            block_time=order.created_at + timedelta(seconds=10),
        )
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            0,
        )

        with self.captureOnCommitCallbacks(execute=True):
            res = submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=txhash,
            )

        self.assertEqual(res.payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(res.payment.raw_metadata.get("review_reason"), "underpayment")
        notif = Notification.objects.get(
            recipient=self.teacher,
            event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            metadata__payment_id=payment.id,
        )
        self.assertFalse(notif.is_read)
        self.assertIn("underpayment", notif.message)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher.email])

    @override_settings(UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES=0)
    def test_zero_grace_minutes_alerts_immediately_and_stays_idempotent(self):
        txhash = "0x" + "a6" * 32
        mail.outbox.clear()

        payment = self._sweep_unasserted_deposit(txhash=txhash)

        self.assertIsNotNone(payment.raw_metadata.get("unasserted_alert_sent_at"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
                metadata__payment_id=payment.id,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)

        # Follow-up sweep does not duplicate
        self.assertEqual(self._run_sweeper_at(timezone.now() + timedelta(minutes=5)), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_teacher_assign_and_credit_marks_stale_needs_review_notification_read(self):
        from payments.providers.crypto_usdt.services import (
            assign_and_credit_crypto_deposit,
        )

        txhash = "0x" + "a7" * 32
        payment = self._sweep_unasserted_deposit(txhash=txhash)
        self._run_sweeper_at(payment.created_at + timedelta(minutes=11))

        stale_notif = Notification.objects.get(
            recipient=self.teacher,
            event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            metadata__payment_id=payment.id,
        )
        self.assertFalse(stale_notif.is_read)

        with self.captureOnCommitCallbacks(execute=True):
            assign_and_credit_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                student=self.student,
                admin_user=self.teacher,
            )

        stale_notif.refresh_from_db()
        self.assertTrue(stale_notif.is_read)
        self.assertIsNotNone(stale_notif.read_at)
