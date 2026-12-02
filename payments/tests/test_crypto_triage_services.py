from datetime import datetime, timedelta
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from notifications.models import Notification
from payments.exceptions import CryptoReviewConflictError
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.providers.crypto_usdt import (
    TRANSFER_TOPIC0,
    BscRpcClient,
    BscRpcTransportError,
    BscTransferVerifier,
    ReceiptOutcome,
    approve_crypto_deposit,
    assign_and_credit_crypto_deposit,
    manual_credit_wrong_token_deposit,
    manual_override_crypto_deposit,
    reject_crypto_deposit,
    reverify_pending_crypto_deposit,
)
from payments.providers.crypto_usdt.rpc import pad_topic_address
from payments.services import create_topup_order
from wallet.models import LedgerEntry, Wallet

PRIMARY_URL = "https://primary.bsc.local"
SECONDARY_URL = "https://secondary.bsc.local"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
OTHER_TOKEN_CONTRACT = "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
ACTIVE_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
SENDER_ADDR = "0x1111111111111111111111111111111111111111"
UNRELATED_ADDR = "0x2222222222222222222222222222222222222222"
BLOCK_HASH = "0x" + "cd" * 32


def encode_uint256(value: int) -> str:
    return "0x" + f"{value:064x}"


def usdt_raw(usd_str: str) -> int:
    return int(Decimal(usd_str) * (Decimal(10) ** 18))


def make_transfer_log(
    *,
    log_index: int,
    contract: str = USDT_CONTRACT,
    from_addr: str = SENDER_ADDR,
    to_addr: str = ACTIVE_ADDR,
    raw_uint256: int,
) -> dict:
    return {
        "logIndex": hex(log_index),
        "address": contract,
        "topics": [
            TRANSFER_TOPIC0,
            pad_topic_address(from_addr),
            pad_topic_address(to_addr),
        ],
        "data": encode_uint256(raw_uint256),
        "removed": False,
    }


def make_transport(
    *,
    tx_block: int = 50_000_000,
    safe_block: int = 50_000_010,
    block_time: datetime | None = None,
    status: int = 1,
    logs: list[dict] | None = None,
    tx_obj: dict | None = None,
    receipt_missing_on_both: bool = False,
    primary_exc: Exception | None = None,
    on_call=None,
):
    ts = int((block_time or timezone.now()).timestamp())

    def _node_data():
        blocks = {
            "finalized": {"number": hex(safe_block)},
            "latest": {"number": hex(safe_block + 20)},
            hex(tx_block): {
                "number": hex(tx_block),
                "hash": BLOCK_HASH,
                "timestamp": hex(ts),
            },
        }
        receipt = (
            None
            if receipt_missing_on_both
            else {
                "blockNumber": hex(tx_block),
                "blockHash": BLOCK_HASH,
                "status": hex(status),
                "logs": logs if logs is not None else [],
            }
        )
        return blocks, receipt

    def transport(url, payload, timeout):
        if on_call is not None:
            on_call(url, payload, timeout)
        if url == PRIMARY_URL and primary_exc is not None:
            raise primary_exc
        method = payload["method"]
        blocks, receipt = _node_data()
        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
        if method == "eth_getBlockByNumber":
            tag = payload["params"][0]
            return {"jsonrpc": "2.0", "id": payload["id"], "result": blocks.get(tag)}
        if method == "eth_getTransactionReceipt":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": receipt}
        if method == "eth_getTransactionByHash":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": tx_obj}
        raise AssertionError(f"Unexpected method {method}")

    return transport


def make_verifier(**kwargs) -> BscTransferVerifier:
    client = BscRpcClient(
        primary_url=PRIMARY_URL,
        secondary_url=SECONDARY_URL,
        chain_id=56,
        transport=make_transport(**kwargs),
    )
    return BscTransferVerifier(client=client)


class CryptoDepositTriageServiceTests(TestCase):
    TXHASH = "0x" + "11" * 32

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.teacher = User.objects.create_user(
            username="triage_teacher",
            email="triage_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.other_teacher = User.objects.create_user(
            username="triage_other_teacher",
            email="triage_other_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_tenant = Tenant.objects.get(
            teacher_profile=self.other_teacher.teacher_profile
        )
        self.student = User.objects.create_user(
            username="triage_student",
            email="triage_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.inactive_student = User.objects.create_user(
            username="triage_inactive_student",
            email="triage_inactive@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_active=False,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )

    def _make_needs_review_payment(
        self,
        *,
        amount: Decimal = Decimal("15.00"),
        order: Order | None = None,
        claimed_by: User | None = None,
        review_reason: str = "below_minimum",
        verified_at: str | None = "2026-12-01T12:00:00+00:00",
        txhash: str | None = None,
        log_index: int | None = 0,
        extra_meta: dict | None = None,
    ) -> Payment:
        tx = txhash or self.TXHASH
        meta = {"review_reason": review_reason}
        if verified_at is not None:
            meta["verified_at"] = verified_at
        if extra_meta:
            meta.update(extra_meta)
        external_id = (
            f"bsc_usdt:{tx}:{log_index}"
            if log_index is not None
            else f"bsc_usdt:{tx}:pending:seed"
        )
        return Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=claimed_by,
            provider="crypto_usdt",
            external_id=external_id,
            txhash=tx,
            log_index=log_index,
            gross_amount=amount,
            fee_amount=Decimal("0.00"),
            net_amount=amount,
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata=meta,
        )

    def test_approve_1click_credits_exact_amount_even_below_min_and_dedups_notifications(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("20.00"),
        )
        payment = self._make_needs_review_payment(
            amount=Decimal("15.50"),
            order=order,
            claimed_by=self.student,
            review_reason="below_minimum",
        )

        with self.captureOnCommitCallbacks(execute=True):
            result = approve_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                admin_user=self.teacher,
            )

        self.assertEqual(result.status, Payment.Status.COMPLETED)
        self.assertEqual(result.reviewed_by_id, self.teacher.id)
        self.assertIsNotNone(result.reviewed_at)

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("15.50"))
        self.assertEqual(wallet.available_balance, Decimal("15.50"))
        entry = LedgerEntry.objects.get(wallet=wallet)
        self.assertEqual(entry.amount, Decimal("15.50"))
        self.assertIn(self.TXHASH, entry.description)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)

        # Single deduplicated notification and email
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.student,
                event_type=Notification.EventType.TOPUP_CREDITED,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("$15.50", mail.outbox[0].body)

        # Second attempt raises conflict
        with self.assertRaises(CryptoReviewConflictError):
            approve_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                admin_user=self.teacher,
            )

    def test_approve_1click_blocks_missing_verified_at_wrong_token_and_unassigned(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("20.00"),
        )
        no_verified = self._make_needs_review_payment(
            amount=Decimal("20.00"),
            order=order,
            claimed_by=self.student,
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "21" * 32,
            log_index=None,
        )
        with self.assertRaises(ValidationError):
            approve_crypto_deposit(
                tenant=self.tenant,
                payment=no_verified,
                admin_user=self.teacher,
            )

        wrong_token = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="wrong_token",
            txhash="0x" + "22" * 32,
            log_index=None,
        )
        with self.assertRaises(ValidationError):
            approve_crypto_deposit(
                tenant=self.tenant,
                payment=wrong_token,
                admin_user=self.teacher,
            )

        unassigned = self._make_needs_review_payment(
            amount=Decimal("25.00"),
            order=None,
            claimed_by=None,
            review_reason="unasserted",
            txhash="0x" + "23" * 32,
            log_index=0,
        )
        with self.assertRaises(ValidationError):
            approve_crypto_deposit(
                tenant=self.tenant,
                payment=unassigned,
                admin_user=self.teacher,
            )

    def test_assign_and_credit_unasserted_deposit_and_rejects_invalid_students_or_races(
        self,
    ):
        payment = self._make_needs_review_payment(
            amount=Decimal("42.00"),
            order=None,
            claimed_by=None,
            review_reason="unasserted",
            txhash="0x" + "31" * 32,
            log_index=2,
            extra_meta={"unasserted": True},
        )

        # Rejects inactive student and teacher role
        with self.assertRaises(ValidationError):
            assign_and_credit_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                student=self.inactive_student,
                admin_user=self.teacher,
            )
        with self.assertRaises(ValidationError):
            assign_and_credit_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                student=self.other_teacher,
                admin_user=self.teacher,
            )

        with self.captureOnCommitCallbacks(execute=True):
            completed = assign_and_credit_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                student=self.student,
                admin_user=self.teacher,
            )

        self.assertEqual(completed.status, Payment.Status.COMPLETED)
        self.assertEqual(completed.claimed_by_id, self.student.id)
        self.assertEqual(completed.reviewed_by_id, self.teacher.id)
        self.assertIsNotNone(completed.reviewed_at)
        self.assertFalse(completed.raw_metadata.get("unasserted"))
        self.assertTrue(completed.raw_metadata.get("was_unasserted"))

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("42.00"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.student,
                event_type=Notification.EventType.TOPUP_CREDITED,
            ).count(),
            1,
        )

        # Cannot assign a deposit that already has claimed_by set
        already_claimed = self._make_needs_review_payment(
            amount=Decimal("20.00"),
            order=None,
            claimed_by=self.student,
            review_reason="underpayment",
            txhash="0x" + "32" * 32,
            log_index=0,
        )
        with self.assertRaises(CryptoReviewConflictError):
            assign_and_credit_crypto_deposit(
                tenant=self.tenant,
                payment=already_claimed,
                student=self.student,
                admin_user=self.teacher,
            )

    def test_manual_credit_wrong_token_updates_amounts_notes_and_credits_wallet(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("30.00"),
        )
        wrong_token = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="wrong_token",
            txhash="0x" + "41" * 32,
            log_index=None,
            extra_meta={"wrong_token_type": "native_bnb", "token_symbol": "BNB"},
        )

        with self.assertRaises(ValidationError):
            manual_credit_wrong_token_deposit(
                tenant=self.tenant,
                payment=wrong_token,
                amount=Decimal("0.00"),
                notes="Agreed BNB conversion",
                admin_user=self.teacher,
            )
        with self.assertRaises(ValidationError):
            manual_credit_wrong_token_deposit(
                tenant=self.tenant,
                payment=wrong_token,
                amount=Decimal("28.50"),
                notes="   ",
                admin_user=self.teacher,
            )

        with self.captureOnCommitCallbacks(execute=True):
            credited = manual_credit_wrong_token_deposit(
                tenant=self.tenant,
                payment=wrong_token,
                amount=Decimal("28.50"),
                notes="Credited 0.05 BNB equivalent per student agreement",
                admin_user=self.teacher,
            )

        self.assertEqual(credited.status, Payment.Status.COMPLETED)
        self.assertEqual(credited.gross_amount, Decimal("28.50"))
        self.assertEqual(credited.net_amount, Decimal("28.50"))
        self.assertEqual(
            credited.raw_metadata["manual_credit_note"],
            "Credited 0.05 BNB equivalent per student agreement",
        )
        self.assertEqual(credited.reviewed_by_id, self.teacher.id)

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("28.50"))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertIn("Credited 0.05 BNB", mail.outbox[0].body)

        # Rejects wrong_token credit on non-wrong_token payment
        normal_review = self._make_needs_review_payment(
            amount=Decimal("20.00"),
            order=None,
            claimed_by=self.student,
            review_reason="first_deposit",
            txhash="0x" + "42" * 32,
            log_index=0,
        )
        with self.assertRaises(ValidationError):
            manual_credit_wrong_token_deposit(
                tenant=self.tenant,
                payment=normal_review,
                amount=Decimal("20.00"),
                notes="Attempted wrong token path",
                admin_user=self.teacher,
            )

    def test_reverify_pending_runs_rpc_outside_atomic_block_and_unlocks_approval(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        txhash = "0x" + "51" * 32
        pending = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash=txhash,
            log_index=None,
        )

        # First: transient RPC outage leaves verified_at=None and NEEDS_REVIEW
        transient_verifier = make_verifier(
            primary_exc=BscRpcTransportError("timeout"),
        )
        res_transient = reverify_pending_crypto_deposit(
            tenant=self.tenant,
            payment=pending,
            admin_user=self.teacher,
            verifier=transient_verifier,
        )
        self.assertFalse(res_transient.resolved)
        self.assertEqual(res_transient.outcome, ReceiptOutcome.RPC_UNAVAILABLE)
        pending.refresh_from_db()
        self.assertEqual(pending.status, Payment.Status.NEEDS_REVIEW)
        self.assertIsNone(pending.raw_metadata.get("verified_at"))

        # Second: RPC recovers, verifies outside DB atomic block, populates verified_at & amounts
        baseline_atomic_depth = len(connection.atomic_blocks)
        observed_atomic_depths = []
        good_verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=2),
            logs=[make_transfer_log(log_index=3, raw_uint256=usdt_raw("25.00"))],
            on_call=lambda _url, _payload, _timeout: observed_atomic_depths.append(
                len(connection.atomic_blocks)
            ),
        )

        res_ok = reverify_pending_crypto_deposit(
            tenant=self.tenant,
            payment=pending,
            admin_user=self.teacher,
            verifier=good_verifier,
        )
        self.assertTrue(res_ok.resolved)
        self.assertEqual(res_ok.outcome, ReceiptOutcome.MATCHED_USDT)
        self.assertTrue(observed_atomic_depths)
        self.assertTrue(
            all(depth == baseline_atomic_depth for depth in observed_atomic_depths)
        )

        pending.refresh_from_db()
        self.assertEqual(pending.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pending.net_amount, Decimal("25.00"))
        self.assertEqual(pending.log_index, 3)
        self.assertEqual(pending.external_id, f"bsc_usdt:{txhash}:3")
        self.assertTrue(pending.raw_metadata.get("verified_at"))

        # Now 1-click Approve & Credit succeeds!
        with self.captureOnCommitCallbacks(execute=True):
            approved = approve_crypto_deposit(
                tenant=self.tenant,
                payment=pending,
                admin_user=self.teacher,
            )
        self.assertEqual(approved.status, Payment.Status.COMPLETED)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("25.00"))

    def test_reverify_pending_transitions_reverted_to_failed_and_bnb_to_wrong_token(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("20.00"),
        )
        reverted_payment = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "52" * 32,
            log_index=None,
        )
        reverted_verifier = make_verifier(status=0, logs=[])
        with self.captureOnCommitCallbacks(execute=True):
            res_rev = reverify_pending_crypto_deposit(
                tenant=self.tenant,
                payment=reverted_payment,
                admin_user=self.teacher,
                verifier=reverted_verifier,
            )
        self.assertTrue(res_rev.resolved)
        reverted_payment.refresh_from_db()
        self.assertEqual(reverted_payment.status, Payment.Status.FAILED)

        bnb_payment = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "53" * 32,
            log_index=None,
        )
        bnb_verifier = make_verifier(
            status=1,
            logs=[],
            tx_obj={
                "from": SENDER_ADDR,
                "to": ACTIVE_ADDR,
                "value": hex(10**17),
            },
        )
        with self.captureOnCommitCallbacks(execute=True):
            res_bnb = reverify_pending_crypto_deposit(
                tenant=self.tenant,
                payment=bnb_payment,
                admin_user=self.teacher,
                verifier=bnb_verifier,
            )
        self.assertTrue(res_bnb.resolved)
        bnb_payment.refresh_from_db()
        self.assertEqual(bnb_payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(bnb_payment.raw_metadata["review_reason"], "wrong_token")
        self.assertTrue(bnb_payment.raw_metadata.get("verified_at"))

    def test_manual_override_credits_rpc_pending_with_audit_note_and_blocks_verified(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("35.00"),
        )
        rpc_pending = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "61" * 32,
            log_index=None,
        )
        with self.assertRaises(ValidationError):
            manual_override_crypto_deposit(
                tenant=self.tenant,
                payment=rpc_pending,
                amount=Decimal("35.00"),
                notes="",
                admin_user=self.teacher,
            )

        with self.captureOnCommitCallbacks(execute=True):
            credited = manual_override_crypto_deposit(
                tenant=self.tenant,
                payment=rpc_pending,
                amount=Decimal("35.00"),
                notes="Confirmed manually on BscScan during dual-RPC outage",
                admin_user=self.teacher,
            )
        self.assertEqual(credited.status, Payment.Status.COMPLETED)
        self.assertEqual(credited.net_amount, Decimal("35.00"))
        self.assertTrue(credited.raw_metadata.get("rpc_bypass_override"))
        self.assertEqual(
            credited.raw_metadata["override_reason"],
            "Confirmed manually on BscScan during dual-RPC outage",
        )
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("35.00"))

        already_verified = self._make_needs_review_payment(
            amount=Decimal("20.00"),
            order=order,
            claimed_by=self.student,
            review_reason="first_deposit",
            txhash="0x" + "62" * 32,
            log_index=0,
        )
        with self.assertRaises(ValidationError):
            manual_override_crypto_deposit(
                tenant=self.tenant,
                payment=already_verified,
                amount=Decimal("20.00"),
                notes="Should fail",
                admin_user=self.teacher,
            )

    def test_reject_crypto_deposit_marks_rejected_keeps_order_open_and_notifies(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        payment = self._make_needs_review_payment(
            amount=Decimal("0.00"),
            order=order,
            claimed_by=self.student,
            review_reason="wrong_token",
            txhash="0x" + "71" * 32,
            log_index=None,
        )

        with self.assertRaises(ValidationError):
            reject_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                reason="   ",
                admin_user=self.teacher,
            )
        with self.assertRaises(ValidationError):
            reject_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                reason="x" * 201,
                admin_user=self.teacher,
            )

        with self.captureOnCommitCallbacks(execute=True):
            rejected = reject_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                reason="Returned wrong-network BUSD off-platform",
                admin_user=self.teacher,
            )

        self.assertEqual(rejected.status, Payment.Status.REJECTED)
        self.assertEqual(rejected.reviewed_by_id, self.teacher.id)
        self.assertIsNotNone(rejected.reviewed_at)
        self.assertEqual(
            rejected.raw_metadata["rejection_reason"],
            "Returned wrong-network BUSD off-platform",
        )

        # Unexpired PENDING order remains open so student can submit another TXID
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PENDING)

        notif = Notification.objects.get(
            recipient=self.student,
            event_type=Notification.EventType.TOPUP_REJECTED,
        )
        self.assertIn("Returned wrong-network BUSD off-platform", notif.message)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Returned wrong-network BUSD off-platform", mail.outbox[0].body)

        with self.assertRaises(CryptoReviewConflictError):
            reject_crypto_deposit(
                tenant=self.tenant,
                payment=payment,
                reason="Duplicate reject",
                admin_user=self.teacher,
            )
