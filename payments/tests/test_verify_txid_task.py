import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import requests
from celery.exceptions import Retry
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.sessions.backends.db import SessionStore
from django.core import mail
from django.core.cache import cache
from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import ConnectionError as RedisConnectionError

from accounts.models import Tenant, User
from notifications.models import Notification
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.providers.crypto_usdt import submit_txid_for_order
from payments.providers.crypto_usdt.rpc import (
    TRANSFER_TOPIC0,
    BscRpcTransportError,
    pad_topic_address,
)
from payments.services import create_topup_order
from payments.tasks import verify_txid_payment_task
from tutor_booking.asgi import application
from wallet.models import LedgerEntry, Wallet

PRIMARY_URL = "https://primary.bsc.local"
SECONDARY_URL = "https://secondary.bsc.local"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
ACTIVE_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
SENDER_ADDR = "0x1111111111111111111111111111111111111111"
TXHASH = "0x" + "ab" * 32
BLOCK_HASH = "0x" + "cd" * 32
DIVERGENT_BLOCK_HASH = "0x" + "ef" * 32


def _encode_uint256(value: int) -> str:
    return "0x" + f"{value:064x}"


def _usdt_raw(usd_str: str) -> int:
    return int(Decimal(usd_str) * (Decimal(10) ** 18))


def _make_usdt_log(*, log_index: int = 0, amount_str: str = "25.00") -> dict:
    return {
        "logIndex": hex(log_index),
        "address": USDT_CONTRACT,
        "topics": [
            TRANSFER_TOPIC0,
            pad_topic_address(SENDER_ADDR),
            pad_topic_address(ACTIVE_ADDR),
        ],
        "data": _encode_uint256(_usdt_raw(amount_str)),
        "removed": False,
    }


def _build_rpc_transport(
    *,
    tx_block: int = 50_000_000,
    safe_block: int = 50_000_010,
    block_time: datetime | None = None,
    status: int = 1,
    logs: list[dict] | None = None,
    receipt_missing: bool = False,
    primary_exc: Exception | None = None,
    divergent_secondary_hash: bool = False,
):
    ts = int((block_time or timezone.now()).timestamp())
    calls: list[tuple[str, str, tuple[float, float]]] = []

    def transport(self_transport, url, payload, timeout):
        method = payload["method"]
        params = payload["params"]
        calls.append((url, method, timeout))
        if url == PRIMARY_URL and primary_exc is not None:
            raise primary_exc
        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
        if method == "eth_getBlockByNumber":
            tag = params[0]
            if tag == "finalized":
                result = {"number": hex(safe_block)}
            elif tag == "latest":
                result = {"number": hex(safe_block + 20)}
            elif tag == hex(tx_block):
                result = {
                    "number": hex(tx_block),
                    "hash": BLOCK_HASH,
                    "timestamp": hex(ts),
                }
            else:
                result = None
            return {"jsonrpc": "2.0", "id": payload["id"], "result": result}
        if method == "eth_getTransactionReceipt":
            if receipt_missing:
                return {"jsonrpc": "2.0", "id": payload["id"], "result": None}
            bhash = (
                DIVERGENT_BLOCK_HASH
                if divergent_secondary_hash and url == SECONDARY_URL
                else BLOCK_HASH
            )
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "blockNumber": hex(tx_block),
                    "blockHash": bhash,
                    "status": hex(status),
                    "logs": logs or [],
                },
            }
        raise AssertionError(f"Unexpected RPC method: {method}")

    return transport, calls


@database_sync_to_async
def _create_session_key(user: User) -> str:
    session = SessionStore()
    session["_auth_user_id"] = str(user.pk)
    session["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
    session["_auth_user_hash"] = user.get_session_auth_hash()
    session.save()
    return session.session_key


async def _connect_ws(user: User) -> WebsocketCommunicator:
    session_key = await _create_session_key(user)
    headers = [(b"cookie", f"sessionid={session_key}".encode("ascii"))]
    communicator = WebsocketCommunicator(
        application, "/ws/notifications/", headers=headers
    )
    connected, _ = await communicator.connect()
    assert connected, f"WebSocket failed to connect for user {user.id}"
    return communicator


async def _drain_frames(
    communicator: WebsocketCommunicator, expected_count: int
) -> list[dict]:
    frames = []
    for _ in range(expected_count):
        frames.append(await communicator.receive_json_from(timeout=3))
    return frames


class _CryptoTaskTestMixin:
    user_prefix = "task"
    with_ingestion_account = True

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.teacher = User.objects.create_user(
            username=f"teacher_{self.user_prefix}",
            email=f"teacher_{self.user_prefix}@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student = User.objects.create_user(
            username=f"student_{self.user_prefix}",
            email=f"student_{self.user_prefix}@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        if self.with_ingestion_account:
            TenantPaymentAccount.objects.create(
                tenant=self.tenant,
                provider="crypto_usdt",
                ingestion_enabled=True,
                config={
                    "ingestion_enabled_at": (
                        timezone.now() - timedelta(days=2)
                    ).isoformat()
                },
            )

    def _seed_prior_crypto_completion(self) -> None:
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'9' * 64}:0",
            txhash="0x" + "9" * 64,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )

    def _create_pending_payment(
        self,
        *,
        amount: Decimal = Decimal("25.00"),
        txhash: str = TXHASH,
        age_minutes: int = 0,
        status: str = Payment.Status.PENDING_VERIFICATION,
        provider: str = "crypto_usdt",
    ) -> tuple[Order, Payment]:
        now = timezone.now()
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=amount,
            currency="USD",
            status=Order.Status.PENDING,
            payment_instructions_snapshot={
                "provider": provider,
                "address": ACTIVE_ADDR,
                "receiving_address": ACTIVE_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=now + timedelta(hours=24),
        )
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider=provider,
            external_id=f"bsc_usdt:{txhash}:pending:{uuid.uuid4().hex}",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=status,
        )
        if age_minutes:
            Payment.objects.filter(pk=payment.pk).update(
                created_at=now - timedelta(minutes=age_minutes)
            )
            payment.refresh_from_db()
        return order, payment


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    AUTO_CREDIT_ENABLED=True,
)
class VerifyTxidTaskLiveCompletionTests(_CryptoTaskTestMixin, TransactionTestCase):
    user_prefix = "verify_task_ws"

    async def test_verify_txid_task_completes_credits_wallet_and_emits_live_student_frames(
        self,
    ):
        await database_sync_to_async(self._seed_prior_crypto_completion)()
        order, payment = await database_sync_to_async(self._create_pending_payment)()
        student_ws = await _connect_ws(self.student)

        transport, calls = _build_rpc_transport(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[_make_usdt_log(log_index=2, amount_str="25.00")],
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            await database_sync_to_async(verify_txid_payment_task)(payment.id)

        frames = await _drain_frames(student_ws, 3)
        frame_types = {f["type"]: f for f in frames}
        self.assertIn("wallet_balance_updated", frame_types)
        self.assertEqual(
            frame_types["wallet_balance_updated"]["available_balance"], "25.00"
        )
        self.assertIn("notification_message", frame_types)
        self.assertEqual(
            frame_types["notification_message"]["event_type"],
            Notification.EventType.TOPUP_CREDITED,
        )
        self.assertIn("topup_status_updated", frame_types)
        self.assertEqual(frame_types["topup_status_updated"]["payment_id"], payment.id)
        self.assertEqual(frame_types["topup_status_updated"]["order_id"], order.id)
        self.assertEqual(
            frame_types["topup_status_updated"]["status"], Payment.Status.COMPLETED
        )

        await student_ws.disconnect()

        await database_sync_to_async(payment.refresh_from_db)()
        await database_sync_to_async(order.refresh_from_db)()
        self.assertEqual(payment.status, Payment.Status.COMPLETED)
        self.assertEqual(order.status, Order.Status.COMPLETED)
        wallet = await database_sync_to_async(Wallet.objects.get)(
            tenant=self.tenant, user=self.student
        )
        self.assertEqual(wallet.settled_balance, Decimal("25.00"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(len(calls) > 0)

    async def test_verify_txid_task_needs_review_emits_teacher_alert_and_student_status_frame(
        self,
    ):
        order, payment = await database_sync_to_async(self._create_pending_payment)()
        student_ws = await _connect_ws(self.student)
        teacher_ws = await _connect_ws(self.teacher)

        transport, _ = _build_rpc_transport(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            await database_sync_to_async(verify_txid_payment_task)(payment.id)

        student_frame = await student_ws.receive_json_from(timeout=3)
        self.assertEqual(student_frame["type"], "topup_status_updated")
        self.assertEqual(student_frame["payment_id"], payment.id)
        self.assertEqual(student_frame["status"], Payment.Status.NEEDS_REVIEW)
        self.assertEqual(student_frame["review_reason"], "first_deposit")

        teacher_frame = await teacher_ws.receive_json_from(timeout=3)
        self.assertEqual(teacher_frame["type"], "notification_message")
        self.assertEqual(
            teacher_frame["event_type"], Notification.EventType.TOPUP_NEEDS_REVIEW
        )

        await student_ws.disconnect()
        await teacher_ws.disconnect()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher.email])


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    AUTO_CREDIT_ENABLED=True,
)
class VerifyTxidTaskIdempotencyTests(_CryptoTaskTestMixin, TestCase):
    user_prefix = "verify_task_idemp"

    def setUp(self):
        super().setUp()
        self._seed_prior_crypto_completion()

    def test_duplicate_execution_and_non_pending_or_missing_payments_are_idempotent(
        self,
    ):
        order, payment = self._create_pending_payment()
        _, manual_payment = self._create_pending_payment(
            txhash=f"0x{21:064x}", provider="manual"
        )
        _, failed_payment = self._create_pending_payment(
            txhash=f"0x{22:064x}", status=Payment.Status.FAILED
        )
        _, review_payment = self._create_pending_payment(
            txhash=f"0x{23:064x}", status=Payment.Status.NEEDS_REVIEW
        )

        transport, calls = _build_rpc_transport(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            with self.captureOnCommitCallbacks(execute=True):
                verify_txid_payment_task(payment.id)

            initial_call_count = len(calls)
            # Duplicate, non-PENDING_VERIFICATION, non-crypto, and missing IDs must make 0 RPC calls
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(
                    verify_txid_payment_task(payment.id), "already_completed"
                )
                self.assertEqual(
                    verify_txid_payment_task(manual_payment.id), "unsupported_provider"
                )
                self.assertEqual(
                    verify_txid_payment_task(failed_payment.id), "already_failed"
                )
                self.assertEqual(
                    verify_txid_payment_task(review_payment.id),
                    "already_needs_review",
                )
                self.assertEqual(verify_txid_payment_task(999999999), "missing")

        self.assertEqual(len(calls), initial_call_count)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("25.00"))
        self.assertEqual(
            LedgerEntry.objects.filter(
                idempotency_key=f"tenant:{self.tenant.id}:payment:{payment.id}:credit"
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    AUTO_CREDIT_ENABLED=True,
)
class TxidOnCommitAndBrokerDownFallbackTests(_CryptoTaskTestMixin, TestCase):
    user_prefix = "broker_fb"

    def setUp(self):
        super().setUp()
        self._seed_prior_crypto_completion()

    def test_submit_txid_enqueues_task_only_on_commit_and_skips_on_rollback(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )

        # Rollback must never enqueue
        with patch.object(verify_txid_payment_task, "delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                try:
                    with transaction.atomic():
                        submit_txid_for_order(
                            tenant=self.tenant,
                            student=self.student,
                            order=order,
                            raw_txhash=TXHASH,
                        )
                        mock_delay.assert_not_called()
                        raise RuntimeError("Force rollback")
                except RuntimeError:
                    pass
            mock_delay.assert_not_called()

        # Commit must enqueue strictly after atomic block finishes
        with patch.object(verify_txid_payment_task, "delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student,
                    order=order,
                    raw_txhash=TXHASH,
                )
                mock_delay.assert_not_called()

            self.assertGreater(len(callbacks), 0)
            mock_delay.assert_called_once_with(res.payment.id)

    def test_broker_down_fallback_uses_short_timeout_and_leaves_pending_on_timeout_or_unfinalized(
        self,
    ):
        order_1 = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )

        # Case 1: Kombu OperationalError + requests.Timeout -> leaves PENDING_VERIFICATION
        observed_timeouts: list[tuple[float, float]] = []

        def timeout_post(self_session, url, json=None, timeout=None, headers=None):
            observed_timeouts.append(timeout)
            raise requests.Timeout("Slow node")

        with patch.object(
            verify_txid_payment_task,
            "delay",
            side_effect=KombuOperationalError("Broker unavailable"),
        ):
            with patch(
                "requests.Session.post",
                autospec=True,
                side_effect=timeout_post,
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    res_1 = submit_txid_for_order(
                        tenant=self.tenant,
                        student=self.student,
                        order=order_1,
                        raw_txhash=TXHASH,
                    )

        res_1.payment.refresh_from_db()
        self.assertEqual(res_1.payment.status, Payment.Status.PENDING_VERIFICATION)
        self.assertTrue(len(observed_timeouts) > 0)
        for connect_t, read_t in observed_timeouts:
            self.assertGreaterEqual(read_t, 3.0)
            self.assertLessEqual(read_t, 4.0)
            self.assertLessEqual(connect_t, 4.0)

        # Case 2: RedisConnectionError + unfinalized receipt -> leaves PENDING_VERIFICATION
        order_2 = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("30.00"),
            currency="USD",
            status=Order.Status.PENDING,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "address": ACTIVE_ADDR,
                "receiving_address": ACTIVE_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        unfinalized_transport, unfin_calls = _build_rpc_transport(
            tx_block=50_000_020,
            safe_block=50_000_010,
            logs=[_make_usdt_log(log_index=0, amount_str="30.00")],
        )
        with patch.object(
            verify_txid_payment_task,
            "delay",
            side_effect=RedisConnectionError("Redis refused connection"),
        ):
            with patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=unfinalized_transport,
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    res_2 = submit_txid_for_order(
                        tenant=self.tenant,
                        student=self.student,
                        order=order_2,
                        raw_txhash="0x" + "cd" * 32,
                    )

        res_2.payment.refresh_from_db()
        self.assertEqual(res_2.payment.status, Payment.Status.PENDING_VERIFICATION)
        self.assertTrue(all(3.0 <= c[2][1] <= 4.0 for c in unfin_calls))

        # Case 3: Broker down + already finalized receipt -> resolves synchronously!
        order_3 = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("35.00"),
            currency="USD",
            status=Order.Status.PENDING,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "address": ACTIVE_ADDR,
                "receiving_address": ACTIVE_ADDR,
            },
            idempotency_key=f"order_{uuid.uuid4().hex}",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        finalized_transport, fin_calls = _build_rpc_transport(
            block_time=order_3.created_at + timedelta(minutes=1),
            logs=[_make_usdt_log(log_index=0, amount_str="35.00")],
        )
        with patch.object(
            verify_txid_payment_task,
            "delay",
            side_effect=KombuOperationalError("Broker down"),
        ):
            with patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=finalized_transport,
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    res_3 = submit_txid_for_order(
                        tenant=self.tenant,
                        student=self.student,
                        order=order_3,
                        raw_txhash="0x" + "ef" * 32,
                    )

        res_3.payment.refresh_from_db()
        self.assertEqual(res_3.payment.status, Payment.Status.COMPLETED)
        self.assertTrue(all(3.0 <= c[2][1] <= 4.0 for c in fin_calls))
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("35.00"))

    def test_non_broker_exceptions_are_not_swallowed_by_fallback(self):
        for exc in (
            ValueError("Unexpected coding error"),
            FileNotFoundError("disk err"),
        ):
            with self.subTest(exc_type=type(exc).__name__):
                order = Order.objects.create(
                    tenant=self.tenant,
                    student=self.student,
                    amount=Decimal("25.00"),
                    currency="USD",
                    status=Order.Status.PENDING,
                    payment_instructions_snapshot={
                        "provider": "crypto_usdt",
                        "address": ACTIVE_ADDR,
                        "receiving_address": ACTIVE_ADDR,
                    },
                    idempotency_key=f"order_{uuid.uuid4().hex}",
                    expires_at=timezone.now() + timedelta(hours=24),
                )
                txh = f"0x{order.id:064x}"
                with patch.object(
                    verify_txid_payment_task,
                    "delay",
                    side_effect=exc,
                ):
                    with self.assertRaises(type(exc)):
                        with self.captureOnCommitCallbacks(execute=True):
                            submit_txid_for_order(
                                tenant=self.tenant,
                                student=self.student,
                                order=order,
                                raw_txhash=txh,
                            )


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    TXID_MISSING_FAIL_MINUTES=10,
)
class MissingTxTimeoutAndRetryTests(_CryptoTaskTestMixin, TransactionTestCase):
    user_prefix = "missing_tx"
    with_ingestion_account = False

    def test_missing_on_both_healthy_nodes_retries_with_backoff_under_10_minutes(self):
        _, payment = self._create_pending_payment(age_minutes=3)
        transport, _ = _build_rpc_transport(receipt_missing=True)

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            for retry_num in (0, 1, 2):
                with self.subTest(retry_num=retry_num):
                    with self.assertRaises(Retry) as ctx:
                        verify_txid_payment_task.apply(
                            args=[payment.id],
                            retries=retry_num,
                            throw=True,
                        )
                    self.assertGreaterEqual(ctx.exception.when, 20)
                    self.assertLessEqual(ctx.exception.when, 30)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING_VERIFICATION)

    async def test_missing_on_both_healthy_nodes_at_10_minutes_fails_and_notifies_student(
        self,
    ):
        order, payment = await database_sync_to_async(self._create_pending_payment)(
            age_minutes=10
        )
        student_ws = await _connect_ws(self.student)

        transport, _ = _build_rpc_transport(receipt_missing=True)
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            await database_sync_to_async(verify_txid_payment_task)(payment.id)

        frames = await _drain_frames(student_ws, 2)
        frame_types = {f["type"]: f for f in frames}
        self.assertIn("notification_message", frame_types)
        self.assertEqual(
            frame_types["notification_message"]["event_type"],
            Notification.EventType.TOPUP_REJECTED,
        )
        self.assertEqual(
            frame_types["notification_message"]["level"],
            Notification.Level.WARNING,
        )
        self.assertIn("topup_status_updated", frame_types)
        self.assertEqual(
            frame_types["topup_status_updated"]["status"],
            Payment.Status.FAILED,
        )
        self.assertEqual(
            frame_types["topup_status_updated"]["failure_reason"],
            "tx_not_found_on_bsc",
        )

        await student_ws.disconnect()

        await database_sync_to_async(payment.refresh_from_db)()
        await database_sync_to_async(order.refresh_from_db)()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        self.assertEqual(
            payment.raw_metadata.get("failure_reason"),
            "tx_not_found_on_bsc",
        )
        error_msg = payment.raw_metadata.get("error_message", "")
        self.assertIn("BNB Smart Chain", error_msg)
        self.assertIn("BEP-20", error_msg)
        # Order stays open so student can submit a corrected TXID
        self.assertEqual(order.status, Order.Status.PENDING)

        notif = await database_sync_to_async(Notification.objects.get)(
            recipient=self.student,
            event_type=Notification.EventType.TOPUP_REJECTED,
        )
        self.assertEqual(notif.level, Notification.Level.WARNING)
        self.assertEqual(
            notif.metadata.get("failure_reason"),
            "tx_not_found_on_bsc",
        )
        self.assertIn("BEP-20", notif.message)
        self.assertEqual(len(mail.outbox), 0)


@override_settings(
    BSC_RPC_PRIMARY_URL=PRIMARY_URL,
    BSC_RPC_SECONDARY_URL=SECONDARY_URL,
    TXID_MISSING_FAIL_MINUTES=10,
    TXID_RPC_OUTAGE_ESCALATION_MINUTES=60,
)
class UnfinalizedAndSixtyMinuteEscalationTests(
    _CryptoTaskTestMixin, TransactionTestCase
):
    user_prefix = "escalate_60m"
    with_ingestion_account = False

    def test_unfinalized_persists_beyond_10_minutes_with_brisk_polling(self):
        _, payment = self._create_pending_payment(age_minutes=25)
        transport, _ = _build_rpc_transport(
            tx_block=50_000_020,
            safe_block=50_000_010,
            status=1,
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
        )

        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=transport,
        ):
            with self.assertRaises(Retry) as ctx:
                verify_txid_payment_task.apply(
                    args=[payment.id],
                    retries=4,
                    throw=True,
                )

        self.assertEqual(ctx.exception.when, 15)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING_VERIFICATION)

    def test_rpc_unavailable_and_divergence_retry_with_backoff_under_60_minutes(self):
        _, pay_rpc = self._create_pending_payment(age_minutes=20, txhash=f"0x{11:064x}")
        rpc_down_transport, _ = _build_rpc_transport(
            primary_exc=BscRpcTransportError("Primary 503"),
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=rpc_down_transport,
        ):
            with self.assertRaises(Retry) as ctx_rpc:
                verify_txid_payment_task.apply(
                    args=[pay_rpc.id],
                    retries=2,
                    throw=True,
                )
        self.assertGreaterEqual(ctx_rpc.exception.when, 15)
        self.assertLessEqual(ctx_rpc.exception.when, 60)
        pay_rpc.refresh_from_db()
        self.assertEqual(pay_rpc.status, Payment.Status.PENDING_VERIFICATION)

        _, pay_div = self._create_pending_payment(age_minutes=20, txhash=f"0x{12:064x}")
        div_transport, _ = _build_rpc_transport(
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
            divergent_secondary_hash=True,
        )
        with patch(
            "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
            autospec=True,
            side_effect=div_transport,
        ):
            with self.assertRaises(Retry) as ctx_div:
                verify_txid_payment_task.apply(
                    args=[pay_div.id],
                    retries=0,
                    throw=True,
                )
        self.assertGreaterEqual(ctx_div.exception.when, 15)
        self.assertLessEqual(ctx_div.exception.when, 60)
        pay_div.refresh_from_db()
        self.assertEqual(pay_div.status, Payment.Status.PENDING_VERIFICATION)

    async def test_60_minute_escalation_transitions_to_needs_review_and_emits_live_frames(
        self,
    ):
        rpc_transport, _ = _build_rpc_transport(
            primary_exc=BscRpcTransportError("Primary RPC outage")
        )
        unfinalized_transport, _ = _build_rpc_transport(
            tx_block=50_000_020,
            safe_block=50_000_010,
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
        )
        divergent_transport, _ = _build_rpc_transport(
            logs=[_make_usdt_log(log_index=0, amount_str="25.00")],
            divergent_secondary_hash=True,
        )

        for idx, (label, transport) in enumerate(
            (
                ("rpc_unavailable", rpc_transport),
                ("unfinalized_stall", unfinalized_transport),
                ("node_divergence", divergent_transport),
            ),
            start=1,
        ):
            with self.subTest(case=label):
                mail.outbox.clear()
                txh = f"0x{idx + 60:064x}"
                order, payment = await database_sync_to_async(
                    self._create_pending_payment
                )(age_minutes=60, txhash=txh)
                student_ws = await _connect_ws(self.student)
                teacher_ws = await _connect_ws(self.teacher)

                with patch(
                    "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                    autospec=True,
                    side_effect=transport,
                ):
                    await database_sync_to_async(verify_txid_payment_task)(payment.id)

                student_frame = await student_ws.receive_json_from(timeout=3)
                self.assertEqual(student_frame["type"], "topup_status_updated")
                self.assertEqual(student_frame["payment_id"], payment.id)
                self.assertEqual(student_frame["order_id"], order.id)
                self.assertEqual(student_frame["status"], Payment.Status.NEEDS_REVIEW)
                self.assertEqual(
                    student_frame["review_reason"], "rpc_verification_pending"
                )

                teacher_frame = await teacher_ws.receive_json_from(timeout=3)
                self.assertEqual(teacher_frame["type"], "notification_message")
                self.assertEqual(
                    teacher_frame["event_type"],
                    Notification.EventType.TOPUP_NEEDS_REVIEW,
                )

                await student_ws.disconnect()
                await teacher_ws.disconnect()

                await database_sync_to_async(payment.refresh_from_db)()
                self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
                self.assertEqual(
                    payment.raw_metadata.get("review_reason"),
                    "rpc_verification_pending",
                )
                self.assertIn("verified_at", payment.raw_metadata)
                self.assertIsNone(payment.raw_metadata.get("verified_at"))

                self.assertEqual(len(mail.outbox), 1)
                self.assertEqual(mail.outbox[0].to, [self.teacher.email])
                notif_count = await database_sync_to_async(
                    Notification.objects.filter(
                        recipient=self.teacher,
                        event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
                        metadata__payment_id=payment.id,
                    ).count
                )()
                self.assertEqual(notif_count, 1)
