import threading
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from accounts.tests.base import RoleTestCase
from notifications.models import Notification
from payments.emails import send_topup_claim_declined_email
from payments.exceptions import ClaimRateLimitError, TopupOrderConflictError
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt.rpc import TRANSFER_TOPIC0, pad_topic_address
from payments.providers.crypto_usdt.services import (
    ReviewReason,
    submit_txid_for_order,
)
from payments.providers.crypto_usdt.sweeper import scan_finalized_blocks
from payments.services import (
    cancel_pending_topup_order,
    create_topup_order,
    decline_topup_claim,
    get_active_pending_order,
    get_recent_expired_topup_orders,
    mark_payment_successful,
    process_manual_topup,
    submit_topup_claim,
)
from payments.tasks import expire_orders_task, send_topup_claim_declined_email_task
from wallet.models import LedgerEntry, Wallet


class DeclineTopupClaimServiceTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        cache.clear()
        mail.outbox.clear()

        self.teacher_user = User.objects.create_user(
            username="teacher_decline_svc",
            email="teacher_decline_svc@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            last_name="Teacher",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(
            teacher_profile=self.teacher_user.teacher_profile
        )
        self.other_teacher_user = User.objects.create_user(
            username="other_teacher_decline_svc",
            email="other_teacher_decline_svc@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_tenant = Tenant.objects.get(
            teacher_profile=self.other_teacher_user.teacher_profile
        )
        self.student_user = User.objects.create_user(
            username="student_decline_svc",
            email="student_decline_svc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            last_name="Student",
            is_email_verified=True,
        )
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_decline_topup_claim_transitions_to_rejected_preserves_claim_fields_and_notifies(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        paid_at = timezone.now() - timedelta(minutes=10)
        with self.captureOnCommitCallbacks(execute=True):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
                txhash="0xinvalid_ref_123",
                paid_at=paid_at,
            )
        mail.outbox.clear()

        teacher_notif = Notification.objects.get(
            recipient=self.teacher_user,
            event_type=Notification.EventType.TOPUP_CLAIM_SUBMITTED,
        )
        self.assertFalse(teacher_notif.is_read)

        ws_events = []
        with patch(
            "notifications.services._broadcast_user_group_event",
            side_effect=lambda payload, user_id, label: ws_events.append(
                (user_id, label, payload)
            ),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                declined = decline_topup_claim(
                    tenant=self.tenant,
                    order=order,
                    reason="Transfer not found on BscScan; please send BEP-20 USDT.",
                    admin_user=self.teacher_user,
                )

        order.refresh_from_db()
        self.assertEqual(declined.status, Order.Status.REJECTED)
        self.assertEqual(order.status, Order.Status.REJECTED)
        self.assertIsNotNone(order.claim_declined_at)
        self.assertEqual(order.claim_declined_by_id, self.teacher_user.id)
        self.assertEqual(
            order.claim_decline_reason,
            "Transfer not found on BscScan; please send BEP-20 USDT.",
        )
        # Forensic claim fields preserved intact
        self.assertIsNotNone(order.claimed_at)
        self.assertEqual(order.claimed_txhash, "0xinvalid_ref_123")
        self.assertEqual(order.claimed_paid_at, paid_at)

        # Zero Payment, Wallet, or LedgerEntry mutations
        self.assertEqual(Payment.objects.filter(order=order).count(), 0)
        self.assertEqual(
            Wallet.objects.filter(tenant=self.tenant, user=self.student_user).count(),
            0,
        )
        self.assertEqual(LedgerEntry.objects.filter(tenant=self.tenant).count(), 0)

        # Teacher unread claim notification auto-marked as read + notification_read WS event
        teacher_notif.refresh_from_db()
        self.assertTrue(teacher_notif.is_read)

        # Student in-platform TOPUP_REJECTED notification created
        student_notif = Notification.objects.get(
            recipient=self.student_user,
            event_type=Notification.EventType.TOPUP_REJECTED,
        )
        self.assertIn(
            "Transfer not found on BscScan; please send BEP-20 USDT.",
            student_notif.message,
        )
        self.assertEqual(student_notif.action_url, reverse("wallet:student_wallet"))

        # Branded email sent to student
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student_user.email])
        self.assertIn(
            "Transfer not found on BscScan; please send BEP-20 USDT.",
            mail.outbox[0].body,
        )
        self.assertIn(f"#{order.id}", mail.outbox[0].body)

        # Live topup_status_updated WS event emitted with order_status=REJECTED
        status_frames = [
            payload
            for uid, _, payload in ws_events
            if uid == self.student_user.id
            and payload.get("type") == "topup_status_updated"
        ]
        self.assertEqual(len(status_frames), 1)
        self.assertEqual(status_frames[0]["order_id"], order.id)
        self.assertEqual(status_frames[0]["order_status"], Order.Status.REJECTED)
        self.assertEqual(status_frames[0]["status"], Order.Status.REJECTED)
        self.assertIn(
            "Transfer not found on BscScan; please send BEP-20 USDT.",
            status_frames[0]["message"],
        )

        # Student is immediately unblocked for a fresh Top-Up Order
        self.assertIsNone(get_active_pending_order(self.tenant, self.student_user))
        new_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        self.assertNotEqual(new_order.id, order.id)
        self.assertEqual(new_order.status, Order.Status.PENDING)

    def test_decline_topup_claim_validation_and_conflict_guards(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
        )
        # Unclaimed order cannot be declined
        with self.assertRaises(TopupOrderConflictError):
            decline_topup_claim(
                tenant=self.tenant,
                order=order,
                reason="Not claimed yet",
                admin_user=self.teacher_user,
            )

        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
        )

        # Empty or >200 char reason rejected
        with self.assertRaises(ValidationError):
            decline_topup_claim(
                tenant=self.tenant,
                order=order,
                reason="   ",
                admin_user=self.teacher_user,
            )
        with self.assertRaises(ValidationError):
            decline_topup_claim(
                tenant=self.tenant,
                order=order,
                reason="x" * 201,
                admin_user=self.teacher_user,
            )

        # Cross-tenant rejected
        with self.assertRaises(PermissionDenied):
            decline_topup_claim(
                tenant=self.other_tenant,
                order=order,
                reason="Wrong tenant",
                admin_user=self.other_teacher_user,
            )

        # Active/completed Payment linked to order blocks decline (409)
        for p_status in (
            Payment.Status.PENDING_VERIFICATION,
            Payment.Status.NEEDS_REVIEW,
            Payment.Status.COMPLETED,
        ):
            p = Payment.objects.create(
                tenant=self.tenant,
                order=order,
                claimed_by=self.student_user,
                provider="crypto_usdt",
                external_id=f"test-lock-{p_status}-{order.id}",
                txhash="0x"
                + (
                    "a1"
                    if p_status == Payment.Status.PENDING_VERIFICATION
                    else "b2" if p_status == Payment.Status.NEEDS_REVIEW else "c3"
                )
                * 32,
                gross_amount=Decimal("30.00"),
                net_amount=Decimal("30.00"),
                status=p_status,
            )
            with self.assertRaises(TopupOrderConflictError):
                decline_topup_claim(
                    tenant=self.tenant,
                    order=order,
                    reason="Active payment blocks",
                    admin_user=self.teacher_user,
                )
            p.delete()

        # Decline succeeds once, then re-declining or declining non-pending raises 409
        decline_topup_claim(
            tenant=self.tenant,
            order=order,
            reason="Invalid transfer",
            admin_user=self.teacher_user,
        )
        with self.assertRaises(TopupOrderConflictError):
            decline_topup_claim(
                tenant=self.tenant,
                order=order,
                reason="Second decline",
                admin_user=self.teacher_user,
            )

        for non_pending in (
            Order.Status.EXPIRED,
            Order.Status.CANCELLED,
            Order.Status.COMPLETED,
        ):
            other = Order.objects.create(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("20.00"),
                status=non_pending,
                idempotency_key=f"non-pending-{non_pending}",
                expires_at=timezone.now() + timedelta(hours=12),
                claimed_at=timezone.now(),
                claimed_paid_at=timezone.now(),
            )
            with self.assertRaises(TopupOrderConflictError):
                decline_topup_claim(
                    tenant=self.tenant,
                    order=other,
                    reason="Too late",
                    admin_user=self.teacher_user,
                )

    def test_rejected_order_terminal_guards_and_phase2_txid_unblocking(self):
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("50.00"),
        )
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash="0xbadclaim",
        )
        decline_topup_claim(
            tenant=self.tenant,
            order=order,
            reason="Wrong network",
            admin_user=self.teacher_user,
        )

        # Terminal guards against REJECTED order
        with self.assertRaises(TopupOrderConflictError):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
            )
        with self.assertRaises(TopupOrderConflictError):
            cancel_pending_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
            )
        with self.assertRaises(TopupOrderConflictError):
            submit_txid_for_order(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
                raw_txhash="0x" + "12" * 32,
            )

        orphan_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="manual",
            external_id="tenant_1:manual_late_guard_check",
            gross_amount=Decimal("50.00"),
            net_amount=Decimal("50.00"),
            status=Payment.Status.INITIATED,
        )
        with self.assertRaises(TopupOrderConflictError):
            mark_payment_successful(payment=orphan_payment)

        # Excluded from active, recent expired, and expire_orders_task
        self.assertIsNone(get_active_pending_order(self.tenant, self.student_user))
        self.assertEqual(
            get_recent_expired_topup_orders(self.tenant, self.student_user), []
        )
        Order.objects.filter(pk=order.pk).update(
            expires_at=timezone.now() - timedelta(hours=1)
        )
        self.assertEqual(expire_orders_task(), 0)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REJECTED)

        # Fresh order created immediately supports automated TXID Submission
        fresh_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("50.00"),
        )
        res = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student_user,
            order=fresh_order,
            raw_txhash="0x" + "34" * 32,
        )
        self.assertTrue(res.created)
        self.assertEqual(res.payment.order_id, fresh_order.id)

    @override_settings(
        BSC_RPC_PRIMARY_URL="https://primary.bsc.local",
        BSC_RPC_SECONDARY_URL="https://secondary.bsc.local",
    )
    def test_post_decline_onchain_deposit_still_captured_by_sweeper_as_unasserted(self):
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        txhash = "0x" + "56" * 32
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash=txhash,
        )
        decline_topup_claim(
            tenant=self.tenant,
            order=order,
            reason="Not confirmed yet",
            admin_user=self.teacher_user,
        )
        self.assertEqual(Payment.objects.filter(txhash=txhash).count(), 0)

        # Real BEP-20 USDT transfer arrives later in finalized block
        usdt_contract = "0x55d398326f99059fF775485246999027B3197955"
        raw_log = {
            "transactionHash": txhash,
            "blockNumber": hex(50_000_010),
            "logIndex": "0x0",
            "address": usdt_contract,
            "topics": [
                TRANSFER_TOPIC0,
                pad_topic_address("0x1111111111111111111111111111111111111111"),
                pad_topic_address(self.VALID_ADDRESS),
            ],
            "data": "0x" + f"{40 * 10**18:064x}",
            "removed": False,
        }
        receipt = {
            "blockNumber": hex(50_000_010),
            "blockHash": "0x" + "ab" * 32,
            "status": "0x1",
            "logs": [raw_log],
        }
        block_ts = hex(int((timezone.now() + timedelta(seconds=10)).timestamp()))

        def _fake_rpc(_client, _url, payload, _timeout):
            method = payload["method"]
            params = payload["params"]
            req_id = payload["id"]
            if method == "eth_chainId":
                return {"jsonrpc": "2.0", "id": req_id, "result": "0x38"}
            if method == "eth_getBlockByNumber":
                tag = params[0]
                if tag == "finalized":
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"number": hex(50_000_020)},
                    }
                if tag == "latest":
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"number": hex(50_000_040)},
                    }
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "number": tag,
                        "hash": "0x" + "ab" * 32,
                        "timestamp": block_ts,
                    },
                }
            if method == "eth_getLogs":
                return {"jsonrpc": "2.0", "id": req_id, "result": [raw_log]}
            if method == "eth_getTransactionReceipt":
                return {"jsonrpc": "2.0", "id": req_id, "result": receipt}
            raise AssertionError(f"Unexpected RPC method: {method}")

        with (
            self.captureOnCommitCallbacks(execute=True),
            patch(
                "payments.providers.crypto_usdt.rpc.RequestsJsonRpcTransport.__call__",
                autospec=True,
                side_effect=_fake_rpc,
            ),
        ):
            captured = scan_finalized_blocks()

        self.assertEqual(captured, 1)
        unasserted = Payment.objects.get(txhash=txhash)
        self.assertEqual(unasserted.status, Payment.Status.NEEDS_REVIEW)
        self.assertIsNone(unasserted.order_id)
        self.assertIsNone(unasserted.claimed_by_id)
        self.assertEqual(
            unasserted.raw_metadata.get("review_reason"),
            ReviewReason.UNASSERTED.value,
        )

    def test_claim_spam_rate_limit_cooldown_and_sliding_window_cap(self):
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        # 1st claim declined -> student immediately unblocked for 2nd claim
        o1 = create_topup_order(
            tenant=self.tenant, student=self.student_user, amount=Decimal("20.00")
        )
        submit_topup_claim(tenant=self.tenant, student=self.student_user, order=o1)
        decline_topup_claim(
            tenant=self.tenant, order=o1, reason="Bad 1", admin_user=self.teacher_user
        )

        o2 = create_topup_order(
            tenant=self.tenant, student=self.student_user, amount=Decimal("20.00")
        )
        submit_topup_claim(tenant=self.tenant, student=self.student_user, order=o2)
        decline_topup_claim(
            tenant=self.tenant, order=o2, reason="Bad 2", admin_user=self.teacher_user
        )

        # After 2 declines, creating an order and submitting automated TXID remain unblocked,
        # while immediate manual claim hits 30m cooldown.
        o3 = create_topup_order(
            tenant=self.tenant, student=self.student_user, amount=Decimal("20.00")
        )
        with self.assertRaises(ClaimRateLimitError):
            submit_topup_claim(tenant=self.tenant, student=self.student_user, order=o3)

        # Backdate both prior declines > 30m ago -> 3rd manual claim succeeds
        Order.objects.filter(pk__in=[o1.pk, o2.pk]).update(
            claim_declined_at=timezone.now() - timedelta(minutes=31)
        )
        submit_topup_claim(tenant=self.tenant, student=self.student_user, order=o3)
        decline_topup_claim(
            tenant=self.tenant, order=o3, reason="Bad 3", admin_user=self.teacher_user
        )

        # After 3 declines in 24h, even after all 30m cooldowns elapse, sliding-window cap blocks manual claims
        Order.objects.filter(pk__in=[o1.pk, o2.pk, o3.pk]).update(
            claim_declined_at=timezone.now() - timedelta(hours=2)
        )
        o4 = create_topup_order(
            tenant=self.tenant, student=self.student_user, amount=Decimal("20.00")
        )
        with self.assertRaises(ClaimRateLimitError):
            submit_topup_claim(tenant=self.tenant, student=self.student_user, order=o4)

        # Automated TXID Submission on o4 is still unblocked
        tx_res = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student_user,
            order=o4,
            raw_txhash="0x" + "78" * 32,
        )
        self.assertTrue(tx_res.created)


class DeclineTopupClaimConcurrencyTests(TransactionTestCase):
    """Real PostgreSQL concurrency race tests for decline_topup_claim."""

    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        cache.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_decline_conc",
            email="teacher_decline_conc@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(
            teacher_profile=self.teacher_user.teacher_profile
        )
        self.student_user = User.objects.create_user(
            username="student_decline_conc",
            email="student_decline_conc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

    def _run_two_worker_race(self, label_a, fn_a, label_b, fn_b):
        barrier = threading.Barrier(2)
        outcomes = []
        unexpected = []
        lock = threading.Lock()

        def _worker(fn, label):
            try:
                barrier.wait(timeout=5)
                fn()
                with lock:
                    outcomes.append((label, "ok"))
            except TopupOrderConflictError:
                with lock:
                    outcomes.append((label, "conflict_409"))
            except Exception as exc:
                with lock:
                    unexpected.append((label, repr(exc)))
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_worker, args=(fn_a, label_a))
        t2 = threading.Thread(target=_worker, args=(fn_b, label_b))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(unexpected, [])
        return dict(outcomes)

    def test_concurrent_decline_and_manual_topup_serialize_cleanly(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash="0xrace_claim_ref",
        )

        outcome_map = self._run_two_worker_race(
            "decline",
            lambda: decline_topup_claim(
                tenant=self.tenant,
                order=Order.objects.get(pk=order.pk),
                reason="Race decline",
                admin_user=self.teacher_user,
            ),
            "manual_topup",
            lambda: process_manual_topup(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("40.00"),
                reference_id="race_manual_ref_1",
                admin_user=self.teacher_user,
            ),
        )
        self.assertEqual(set(outcome_map.keys()), {"decline", "manual_topup"})

        order.refresh_from_db()
        wallet = Wallet.objects.filter(
            tenant=self.tenant, user=self.student_user
        ).first()
        if (
            outcome_map["decline"] == "ok"
            and outcome_map["manual_topup"] == "conflict_409"
        ):
            # Manual topup lost the race after order became REJECTED (if linked) or declined cleanly
            self.assertEqual(order.status, Order.Status.REJECTED)
            self.assertEqual(
                wallet.settled_balance if wallet else Decimal("0.00"), Decimal("0.00")
            )
        elif (
            outcome_map["manual_topup"] == "ok"
            and outcome_map["decline"] == "conflict_409"
        ):
            # Manual topup credited first and completed the order; decline saw 409
            self.assertEqual(order.status, Order.Status.COMPLETED)
            self.assertEqual(wallet.settled_balance, Decimal("40.00"))
        else:
            # Note: if process_manual_topup ran AFTER decline committed, process_manual_topup
            # creates a standalone manual Payment (matching_order=None) because order is REJECTED.
            # Either way, decline must NEVER overwrite a COMPLETED order, and wallet matches Payments!
            self.assertEqual(order.status, Order.Status.REJECTED)
            self.assertEqual(Payment.objects.filter(order=order).count(), 0)

    def test_concurrent_decline_and_submit_txid_serialize_on_order_lock(self):
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
        )
        # Claimed order where teacher declines while student races submit_txid_for_order
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash="0xclaimed_race",
        )

        outcome_map = self._run_two_worker_race(
            "decline",
            lambda: decline_topup_claim(
                tenant=self.tenant,
                order=Order.objects.get(pk=order.pk),
                reason="Concurrent decline vs txid",
                admin_user=self.teacher_user,
            ),
            "submit_txid",
            lambda: submit_txid_for_order(
                tenant=self.tenant,
                student=self.student_user,
                order=Order.objects.get(pk=order.pk),
                raw_txhash="0x" + "99" * 32,
            ),
        )
        self.assertEqual(
            outcome_map,
            {"decline": "ok", "submit_txid": "conflict_409"},
        )
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REJECTED)
        self.assertEqual(Payment.objects.filter(order=order).count(), 0)


class DeclineTopupClaimEmailAndTaskTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_decline_email",
            email="teacher_decline_email@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(
            teacher_profile=self.teacher_user.teacher_profile
        )
        self.student_user = User.objects.create_user(
            username="student_decline_email",
            email="student_decline_email@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Liam",
            is_email_verified=True,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_send_topup_claim_declined_email_and_task_deduplicate(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("35.00"),
        )
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash="0xclaim_email_ref",
        )
        Order.objects.filter(pk=order.pk).update(
            status=Order.Status.REJECTED,
            claim_declined_at=timezone.now(),
            claim_declined_by=self.teacher_user,
            claim_decline_reason="Sent on TRC-20 instead of BEP-20.",
        )
        order.refresh_from_db()

        self.assertTrue(send_topup_claim_declined_email(order))
        # Deduplicated second call does not send duplicate email
        self.assertFalse(send_topup_claim_declined_email(order))
        self.assertEqual(len(mail.outbox), 1)

        msg = mail.outbox[0]
        self.assertIn(f"Order #{order.id}", msg.subject)
        self.assertIn("Sent on TRC-20 instead of BEP-20.", msg.body)
        self.assertIn("0xclaim_email_ref", msg.body)
        self.assertEqual(len(msg.alternatives), 1)
        html_body, mime_type = msg.alternatives[0]
        self.assertEqual(mime_type, "text/html")
        self.assertIn("Claim Declined", html_body)
        self.assertIn("Sent on TRC-20 instead of BEP-20.", html_body)

        # Task handles missing order safely and succeeds on real order after cache clear
        self.assertFalse(send_topup_claim_declined_email_task(99999999))
        cache.clear()
        mail.outbox.clear()
        self.assertTrue(send_topup_claim_declined_email_task(order.id))
        self.assertEqual(len(mail.outbox), 1)


class DeclineTopupClaimViewTests(RoleTestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.other_teacher_user = User.objects.create_user(
            username="other_teacher_claim_view",
            email="other_teacher_claim_view@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        cls.other_tenant = Tenant.objects.get(
            teacher_profile=cls.other_teacher_user.teacher_profile
        )
        PaymentAddress.objects.create(
            tenant=cls.tenant,
            provider="crypto_usdt",
            address=cls.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        TermsAcceptance.objects.create(
            user=cls.student_user,
            tenant=cls.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()

    def test_decline_claim_view_auth_validation_conflict_and_ajax_refresh(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("45.00"),
        )
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
            txhash="0xview_claim_ref",
        )
        url = reverse("payments:claim_decline", args=[order.id])

        # Dashboard renders Decline button & modal
        dash_resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "btn-decline-claim")
        self.assertContains(dash_resp, 'id="declineClaimModal"')
        self.assertContains(dash_resp, url)

        # Student & anonymous rejected, GET disallowed
        self.assertEqual(self.anon_client.post(url, {"reason": "No"}).status_code, 302)
        self.assertEqual(
            self.student_client.post(url, {"reason": "No"}).status_code, 403
        )
        self.assertEqual(self.teacher_client.get(url).status_code, 405)

        # Cross-tenant order returns 404
        other_order = Order.objects.create(
            tenant=self.other_tenant,
            student=self.student_user,
            amount=Decimal("20.00"),
            status=Order.Status.PENDING,
            idempotency_key="cross-tenant-decline-view",
            expires_at=timezone.now() + timedelta(hours=12),
            claimed_at=timezone.now(),
            claimed_paid_at=timezone.now(),
        )
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:claim_decline", args=[other_order.id]),
                {"reason": "Wrong workspace"},
            ).status_code,
            404,
        )

        # Blank and >200 char reasons return 400
        bad_blank = self.teacher_client.post(url, {"reason": "   "})
        self.assertEqual(bad_blank.status_code, 400)
        self.assertFalse(bad_blank.json()["success"])

        bad_long = self.teacher_client.post(url, {"reason": "a" * 201})
        self.assertEqual(bad_long.status_code, 400)

        # Valid POST declines claim, clears queue & updates badge count
        with self.captureOnCommitCallbacks(execute=True):
            ok_resp = self.teacher_client.post(
                url,
                {"reason": "Invalid transaction reference provided."},
            )
        self.assertEqual(ok_resp.status_code, 200)
        data = ok_resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["order_id"], order.id)
        self.assertEqual(data["order_status"], Order.Status.REJECTED)
        self.assertEqual(data["needs_action_count"], 0)
        self.assertNotIn("0xview_claim_ref", data["claims_html"])
        self.assertIn("overview_html", data)

        # Stale/re-submitted request returns 409 Conflict
        stale_resp = self.teacher_client.post(
            url,
            {"reason": "Retry decline"},
        )
        self.assertEqual(stale_resp.status_code, 409)
        self.assertFalse(stale_resp.json()["success"])

    def test_student_topup_claim_endpoint_returns_429_on_spam_rate_limit(self):
        # Two recently declined claims trigger 30m cooldown on 3rd manual claim
        for idx in range(2):
            o = create_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("20.00"),
            )
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=o,
                txhash=f"0xspam_{idx}",
            )
            decline_topup_claim(
                tenant=self.tenant,
                order=o,
                reason=f"Invalid claim {idx}",
                admin_user=self.teacher_user,
            )

        fresh = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        resp = self.student_client.post(
            reverse("wallet:student_topup_claim", args=[fresh.id]),
            {"txhash": "0xspam_3"},
        )
        self.assertEqual(resp.status_code, 429)
        payload = resp.json()
        self.assertFalse(payload["success"])
        self.assertIn("Please wait", payload["error"])
        self.assertGreater(payload.get("retry_after", 0), 0)
