from datetime import datetime, timedelta
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from notifications.models import Notification
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.providers.crypto_usdt import (
    TRANSFER_TOPIC0,
    BscRpcClient,
    BscRpcTransportError,
    BscTransferVerifier,
    ReceiptOutcome,
    submit_txid_for_order,
    verify_crypto_payment,
)
from payments.providers.crypto_usdt.rpc import pad_topic_address
from payments.services import process_manual_topup
from wallet.models import LedgerEntry, Wallet

PRIMARY_URL = "https://primary.bsc.local"
SECONDARY_URL = "https://secondary.bsc.local"
USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
OTHER_TOKEN_CONTRACT = "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
ACTIVE_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
RETIRED_ADDR = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"
SENDER_ADDR = "0x1111111111111111111111111111111111111111"
UNRELATED_ADDR = "0x2222222222222222222222222222222222222222"
TXHASH = "0x" + "ab" * 32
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


def make_verifier(
    *,
    tx_block: int = 50_000_000,
    safe_block: int = 50_000_010,
    block_time: datetime | None = None,
    status: int = 1,
    logs: list[dict] | None = None,
    tx_obj: dict | None = None,
    receipt_missing_on_both: bool = False,
    primary_exc: Exception | None = None,
    secondary_block_override: int | None = None,
) -> BscTransferVerifier:
    ts = int((block_time or timezone.now()).timestamp())

    def _node_data(is_secondary: bool = False):
        latest = safe_block + 20
        finalized = (
            secondary_block_override
            if is_secondary and secondary_block_override is not None
            else safe_block
        )
        blocks = {
            "finalized": {"number": hex(finalized)},
            "latest": {"number": hex(latest)},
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
                "logs": logs or [],
            }
        )
        return {"blocks": blocks, "receipt": receipt, "tx": tx_obj}

    nodes = {PRIMARY_URL: _node_data(False), SECONDARY_URL: _node_data(True)}

    def transport(url, payload, timeout):
        if url == PRIMARY_URL and primary_exc is not None:
            raise primary_exc
        node = nodes[url]
        method = payload["method"]
        params = payload["params"]
        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x38"}
        if method == "eth_getBlockByNumber":
            return {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": node["blocks"].get(params[0]),
            }
        if method == "eth_getTransactionReceipt":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": node["receipt"]}
        if method == "eth_getTransactionByHash":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": node["tx"]}
        raise AssertionError(f"Unexpected RPC method: {method}")

    client = BscRpcClient(
        primary_url=PRIMARY_URL,
        secondary_url=SECONDARY_URL,
        transport=transport,
    )
    return BscTransferVerifier(client=client)


class VerifyCryptoPaymentRoutingTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()

        self.teacher = User.objects.create_user(
            username="teacher_verify_route",
            email="teacher_verify_route@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student = User.objects.create_user(
            username="student_verify_route",
            email="student_verify_route@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.active_addr = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=ACTIVE_ADDR,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.retired_addr = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=RETIRED_ADDR,
            status=PaymentAddress.Status.RETIRED,
            retired_at=timezone.now() - timedelta(days=2),
        )
        self.enabled_at = timezone.now() - timedelta(days=5)
        self.account = TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
            config={"ingestion_enabled_at": self.enabled_at.isoformat()},
        )

    def _seed_prior_crypto_completion(self):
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

    def _create_order_and_pending_payment(
        self,
        *,
        amount: Decimal = Decimal("25.00"),
        txhash: str = TXHASH,
        status: str = Order.Status.PENDING,
        created_at: datetime | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[Order, Payment]:
        import uuid

        now = timezone.now()
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=amount,
            currency="USD",
            status=status,
            payment_instructions_snapshot={
                "provider": "crypto_usdt",
                "address": ACTIVE_ADDR,
                "receiving_address": ACTIVE_ADDR,
            },
            idempotency_key=f"test_order_{uuid.uuid4().hex}",
            expires_at=expires_at or (now + timedelta(hours=24)),
        )
        if created_at is not None:
            Order.objects.filter(pk=order.pk).update(created_at=created_at)
            order.refresh_from_db()

        res = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=txhash,
        )
        return order, res.payment

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_auto_credits_when_all_eligibility_gates_pass(self):
        self._seed_prior_crypto_completion()
        order, payment = self._create_order_and_pending_payment(amount=Decimal("25.00"))
        block_time = order.created_at + timedelta(minutes=3)
        verifier = make_verifier(
            block_time=block_time,
            logs=[make_transfer_log(log_index=4, raw_uint256=usdt_raw("25.00"))],
        )

        with self.captureOnCommitCallbacks(execute=True):
            routing = verify_crypto_payment(payment=payment, verifier=verifier)

        self.assertTrue(routing.resolved)
        self.assertEqual(routing.outcome, ReceiptOutcome.MATCHED_USDT)
        payment.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.COMPLETED)
        self.assertEqual(payment.external_id, f"bsc_usdt:{TXHASH}:4")
        self.assertEqual(payment.log_index, 4)
        self.assertEqual(payment.net_amount, Decimal("25.00"))
        self.assertIsNotNone(payment.raw_metadata.get("verified_at"))
        self.assertEqual(order.status, Order.Status.COMPLETED)

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("25.00"))
        entry = LedgerEntry.objects.get(
            idempotency_key=f"tenant:{self.tenant.id}:payment:{payment.id}:credit"
        )
        self.assertEqual(entry.description, f"BEP-20 USDT deposit: {TXHASH}")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_first_crypto_deposit_routes_to_needs_review_even_with_prior_manual_deposit(
        self,
    ):
        process_manual_topup(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("20.00"),
            reference_id="manual_prior_001",
            admin_user=self.teacher,
        )
        mail.outbox.clear()

        order, payment = self._create_order_and_pending_payment(amount=Decimal("25.00"))
        verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )

        with self.captureOnCommitCallbacks(execute=True):
            verify_crypto_payment(payment=payment, verifier=verifier)

        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(payment.raw_metadata.get("review_reason"), "first_deposit")
        self.assertIsNotNone(payment.raw_metadata.get("verified_at"))
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_NEEDS_REVIEW,
            ).count(),
            1,
        )

    @override_settings(AUTO_CREDIT_ENABLED=False)
    def test_auto_credit_disabled_routes_exact_deposit_to_needs_review(self):
        self._seed_prior_crypto_completion()
        order, payment = self._create_order_and_pending_payment(amount=Decimal("25.00"))
        verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )

        verify_crypto_payment(payment=payment, verifier=verifier)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(
            payment.raw_metadata.get("review_reason"), "auto_credit_disabled"
        )
        self.assertIsNotNone(payment.raw_metadata.get("verified_at"))

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_ingestion_disabled_routes_to_needs_review(self):
        self._seed_prior_crypto_completion()
        self.account.ingestion_enabled = False
        self.account.save(update_fields=["ingestion_enabled"])

        order, payment = self._create_order_and_pending_payment(amount=Decimal("25.00"))
        verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=payment, verifier=verifier)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_routes_amount_mismatches_and_tier_limits_to_needs_review(self):
        self._seed_prior_crypto_completion()
        cases = [
            ("underpayment", Decimal("25.00"), "24.50", "underpayment"),
            ("overpayment", Decimal("25.00"), "26.00", "overpayment"),
            ("above_ceiling", Decimal("150.01"), "150.01", "above_ceiling"),
            ("below_minimum", Decimal("20.00"), "15.00", "underpayment"),
        ]
        for idx, (label, order_amt, sent_str, expected_reason) in enumerate(cases):
            txh = f"0x{idx:064x}"
            with self.subTest(label=label):
                order, payment = self._create_order_and_pending_payment(
                    amount=order_amt, txhash=txh
                )
                verifier = make_verifier(
                    block_time=order.created_at + timedelta(minutes=1),
                    logs=[
                        make_transfer_log(log_index=0, raw_uint256=usdt_raw(sent_str))
                    ],
                )
                verify_crypto_payment(payment=payment, verifier=verifier)
                payment.refresh_from_db()
                self.assertEqual(payment.status, Payment.Status.NEEDS_REVIEW)
                self.assertEqual(
                    payment.raw_metadata.get("review_reason"), expected_reason
                )
                self.assertEqual(payment.net_amount, Decimal(sent_str))
                self.assertIsNotNone(payment.raw_metadata.get("verified_at"))

        # Exact match on an order below min_topup_amount (e.g. if min_topup raised after order)
        self.tenant.min_topup_amount = Decimal("30.00")
        self.tenant.save(update_fields=["min_topup_amount"])
        txh_min = f"0x{99:064x}"
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="below_min_order_key",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        res = submit_txid_for_order(
            tenant=self.tenant, student=self.student, order=order, raw_txhash=txh_min
        )
        verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=res.payment, verifier=verifier)
        res.payment.refresh_from_db()
        self.assertEqual(res.payment.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(res.payment.raw_metadata.get("review_reason"), "below_minimum")

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_retired_address_and_late_or_expired_orders_route_to_needs_review(self):
        self._seed_prior_crypto_completion()

        # Retired address
        order_ret, pay_ret = self._create_order_and_pending_payment(
            amount=Decimal("25.00"), txhash=f"0x{11:064x}"
        )
        verifier_ret = make_verifier(
            block_time=order_ret.created_at + timedelta(minutes=1),
            logs=[
                make_transfer_log(
                    log_index=0,
                    to_addr=RETIRED_ADDR,
                    raw_uint256=usdt_raw("25.00"),
                )
            ],
        )
        verify_crypto_payment(payment=pay_ret, verifier=verifier_ret)
        pay_ret.refresh_from_db()
        self.assertEqual(pay_ret.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pay_ret.raw_metadata.get("review_reason"), "retired_address")

        # Late block_time > order.expires_at on PENDING order
        order_late, pay_late = self._create_order_and_pending_payment(
            amount=Decimal("25.00"), txhash=f"0x{12:064x}"
        )
        verifier_late = make_verifier(
            block_time=order_late.expires_at + timedelta(minutes=5),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=pay_late, verifier=verifier_late)
        pay_late.refresh_from_db()
        self.assertEqual(pay_late.status, Payment.Status.NEEDS_REVIEW)

        # EXPIRED order within 7d
        now = timezone.now()
        order_exp, pay_exp = self._create_order_and_pending_payment(
            amount=Decimal("25.00"),
            txhash=f"0x{13:064x}",
            status=Order.Status.EXPIRED,
            created_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=1),
        )
        verifier_exp = make_verifier(
            block_time=order_exp.created_at + timedelta(minutes=5),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=pay_exp, verifier=verifier_exp)
        pay_exp.refresh_from_db()
        self.assertEqual(pay_exp.status, Payment.Status.NEEDS_REVIEW)

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_pre_order_deposit_boundary_needs_review_vs_historical_failed(self):
        self._seed_prior_crypto_completion()
        now = timezone.now()

        # Within 24h before order.created_at AND >= ingestion_enabled_at -> NEEDS_REVIEW
        order_recent, pay_recent = self._create_order_and_pending_payment(
            amount=Decimal("25.00"),
            txhash=f"0x{21:064x}",
            created_at=now,
            expires_at=now + timedelta(hours=24),
        )
        verifier_recent = make_verifier(
            block_time=order_recent.created_at - timedelta(hours=2),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=pay_recent, verifier=verifier_recent)
        pay_recent.refresh_from_db()
        self.assertEqual(pay_recent.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(
            pay_recent.raw_metadata.get("review_reason"), "pre_order_deposit"
        )

        # Older than 24h before order.created_at -> FAILED (historical_transaction)
        order_old24, pay_old24 = self._create_order_and_pending_payment(
            amount=Decimal("25.00"),
            txhash=f"0x{22:064x}",
            created_at=now,
            expires_at=now + timedelta(hours=24),
        )
        verifier_old24 = make_verifier(
            block_time=order_old24.created_at - timedelta(hours=25),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=pay_old24, verifier=verifier_old24)
        pay_old24.refresh_from_db()
        order_old24.refresh_from_db()
        self.assertEqual(pay_old24.status, Payment.Status.FAILED)
        self.assertEqual(
            pay_old24.raw_metadata.get("failure_reason"), "historical_transaction"
        )
        self.assertEqual(order_old24.status, Order.Status.PENDING)

        # Before ingestion_enabled_at (even if within 24h of order.created_at) -> FAILED
        self.account.config = {
            "ingestion_enabled_at": (now - timedelta(minutes=30)).isoformat()
        }
        self.account.save(update_fields=["config"])
        order_pre_act, pay_pre_act = self._create_order_and_pending_payment(
            amount=Decimal("25.00"),
            txhash=f"0x{23:064x}",
            created_at=now,
            expires_at=now + timedelta(hours=24),
        )
        verifier_pre_act = make_verifier(
            block_time=now - timedelta(hours=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(payment=pay_pre_act, verifier=verifier_pre_act)
        pay_pre_act.refresh_from_db()
        self.assertEqual(pay_pre_act.status, Payment.Status.FAILED)
        self.assertEqual(
            pay_pre_act.raw_metadata.get("failure_reason"), "historical_transaction"
        )

        # Even when order.created_at <= block_time < ingestion_enabled_at -> FAILED
        order_post_order_pre_act, pay_post_order_pre_act = (
            self._create_order_and_pending_payment(
                amount=Decimal("25.00"),
                txhash=f"0x{24:064x}",
                created_at=now - timedelta(hours=2),
                expires_at=now + timedelta(hours=22),
            )
        )
        verifier_post_order_pre_act = make_verifier(
            block_time=now - timedelta(hours=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        verify_crypto_payment(
            payment=pay_post_order_pre_act, verifier=verifier_post_order_pre_act
        )
        pay_post_order_pre_act.refresh_from_db()
        self.assertEqual(pay_post_order_pre_act.status, Payment.Status.FAILED)
        self.assertEqual(
            pay_post_order_pre_act.raw_metadata.get("failure_reason"),
            "historical_transaction",
        )

    def test_reverted_wrong_recipient_and_dust_route_to_failed_keeping_order_open(self):
        # Reverted
        order_rev, pay_rev = self._create_order_and_pending_payment(
            txhash=f"0x{31:064x}"
        )
        verify_crypto_payment(payment=pay_rev, verifier=make_verifier(status=0))
        pay_rev.refresh_from_db()
        order_rev.refresh_from_db()
        self.assertEqual(pay_rev.status, Payment.Status.FAILED)
        self.assertEqual(order_rev.status, Order.Status.PENDING)

        # Wrong recipient
        order_wr, pay_wr = self._create_order_and_pending_payment(txhash=f"0x{32:064x}")
        verify_crypto_payment(
            payment=pay_wr,
            verifier=make_verifier(
                logs=[
                    make_transfer_log(
                        log_index=0,
                        to_addr=UNRELATED_ADDR,
                        raw_uint256=usdt_raw("25.00"),
                    )
                ],
                tx_obj={"from": SENDER_ADDR, "to": UNRELATED_ADDR, "value": "0x0"},
            ),
        )
        pay_wr.refresh_from_db()
        order_wr.refresh_from_db()
        self.assertEqual(pay_wr.status, Payment.Status.FAILED)
        self.assertEqual(order_wr.status, Order.Status.PENDING)

        # Below dust threshold ($0.99)
        order_dust, pay_dust = self._create_order_and_pending_payment(
            txhash=f"0x{33:064x}"
        )
        verify_crypto_payment(
            payment=pay_dust,
            verifier=make_verifier(
                logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("0.99"))]
            ),
        )
        pay_dust.refresh_from_db()
        order_dust.refresh_from_db()
        self.assertEqual(pay_dust.status, Payment.Status.FAILED)
        self.assertEqual(
            pay_dust.raw_metadata.get("failure_reason"), "below_dust_threshold"
        )
        self.assertEqual(order_dust.status, Order.Status.PENDING)

    def test_native_bnb_and_wrong_erc20_route_to_needs_review_wrong_token(self):
        order_bnb, pay_bnb = self._create_order_and_pending_payment(
            txhash=f"0x{41:064x}"
        )
        verify_crypto_payment(
            payment=pay_bnb,
            verifier=make_verifier(
                logs=[],
                tx_obj={
                    "from": SENDER_ADDR,
                    "to": ACTIVE_ADDR,
                    "value": hex(10**17),
                },
            ),
        )
        pay_bnb.refresh_from_db()
        self.assertEqual(pay_bnb.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pay_bnb.raw_metadata.get("review_reason"), "wrong_token")
        self.assertEqual(pay_bnb.raw_metadata.get("token_symbol"), "BNB")
        self.assertEqual(pay_bnb.gross_amount, Decimal("0.00"))
        self.assertEqual(pay_bnb.net_amount, Decimal("0.00"))
        self.assertEqual(pay_bnb.external_id, f"bsc_usdt:0x{41:064x}:wrong_token")

        order_erc, pay_erc = self._create_order_and_pending_payment(
            txhash=f"0x{42:064x}"
        )
        verify_crypto_payment(
            payment=pay_erc,
            verifier=make_verifier(
                logs=[
                    make_transfer_log(
                        log_index=1,
                        contract=OTHER_TOKEN_CONTRACT,
                        raw_uint256=usdt_raw("25.00"),
                    )
                ]
            ),
        )
        pay_erc.refresh_from_db()
        self.assertEqual(pay_erc.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pay_erc.raw_metadata.get("review_reason"), "wrong_token")
        self.assertEqual(pay_erc.gross_amount, Decimal("0.00"))
        self.assertEqual(pay_erc.net_amount, Decimal("0.00"))

    def test_batch_multiple_usdt_logs_splits_and_handles_all_dust_or_existing_logs(
        self,
    ):
        # Case 1: 3 logs in batch (1 dust, 1 non-matching $10, 1 exact-matching $25)
        batch_tx = f"0x{51:064x}"
        order, pay = self._create_order_and_pending_payment(
            amount=Decimal("25.00"), txhash=batch_tx
        )
        verifier = make_verifier(
            logs=[
                make_transfer_log(log_index=0, raw_uint256=usdt_raw("0.50")),
                make_transfer_log(log_index=1, raw_uint256=usdt_raw("10.00")),
                make_transfer_log(log_index=3, raw_uint256=usdt_raw("25.00")),
            ]
        )
        routing = verify_crypto_payment(payment=pay, verifier=verifier)
        self.assertTrue(routing.resolved)
        self.assertEqual(routing.outcome, ReceiptOutcome.MULTIPLE_USDT_LOGS)

        pay.refresh_from_db()
        self.assertEqual(pay.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pay.log_index, 3)  # exact-matching Order.amount preferred
        self.assertEqual(pay.net_amount, Decimal("25.00"))
        self.assertEqual(pay.external_id, f"bsc_usdt:{batch_tx}:3")
        self.assertEqual(pay.raw_metadata.get("review_reason"), "multiple_transfers")

        all_batch_rows = list(
            Payment.objects.filter(provider="crypto_usdt", txhash=batch_tx).order_by(
                "log_index"
            )
        )
        self.assertEqual(len(all_batch_rows), 2)  # dust log_index=0 ignored
        unlinked = all_batch_rows[0]
        self.assertEqual(unlinked.log_index, 1)
        self.assertEqual(unlinked.net_amount, Decimal("10.00"))
        self.assertIsNone(unlinked.order_id)
        self.assertIsNone(unlinked.claimed_by_id)
        self.assertEqual(unlinked.status, Payment.Status.NEEDS_REVIEW)

        # Case 2: All logs in batch are < DUST_THRESHOLD -> FAILED
        dust_batch_tx = f"0x{52:064x}"
        order_db, pay_db = self._create_order_and_pending_payment(txhash=dust_batch_tx)
        verify_crypto_payment(
            payment=pay_db,
            verifier=make_verifier(
                logs=[
                    make_transfer_log(log_index=0, raw_uint256=usdt_raw("0.40")),
                    make_transfer_log(log_index=1, raw_uint256=usdt_raw("0.50")),
                ]
            ),
        )
        pay_db.refresh_from_db()
        self.assertEqual(pay_db.status, Payment.Status.FAILED)
        self.assertEqual(
            pay_db.raw_metadata.get("failure_reason"), "below_dust_threshold"
        )

        # Case 3: Existing (txhash, log_index) row in DB is skipped cleanly when splitting
        partial_tx = f"0x{53:064x}"
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{partial_tx}:1",
            txhash=partial_tx,
            log_index=1,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        order_p2 = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("10.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="partial_batch_order_2",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        pending_p2 = Payment.objects.create(
            tenant=self.tenant,
            order=order_p2,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{partial_tx}:pending:manual_seed",
            txhash=partial_tx,
            log_index=None,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        verify_crypto_payment(
            payment=pending_p2,
            verifier=make_verifier(
                logs=[
                    make_transfer_log(log_index=1, raw_uint256=usdt_raw("25.00")),
                    make_transfer_log(log_index=2, raw_uint256=usdt_raw("10.00")),
                ]
            ),
        )
        pending_p2.refresh_from_db()
        self.assertEqual(pending_p2.status, Payment.Status.NEEDS_REVIEW)
        self.assertEqual(pending_p2.log_index, 2)
        self.assertEqual(pending_p2.net_amount, Decimal("10.00"))
        self.assertEqual(
            Payment.objects.filter(provider="crypto_usdt", txhash=partial_tx).count(),
            2,
        )

    def test_transient_outcomes_leave_pending_verification_and_stale_lock_skips(self):
        order, payment = self._create_order_and_pending_payment(txhash=f"0x{61:064x}")
        for outcome, verifier in (
            (
                ReceiptOutcome.NOT_FOUND,
                make_verifier(receipt_missing_on_both=True),
            ),
            (
                ReceiptOutcome.UNFINALIZED,
                make_verifier(tx_block=50_000_020, safe_block=50_000_010),
            ),
            (
                ReceiptOutcome.RPC_UNAVAILABLE,
                make_verifier(primary_exc=BscRpcTransportError("timeout")),
            ),
        ):
            with self.subTest(outcome=outcome):
                res = verify_crypto_payment(payment=payment, verifier=verifier)
                self.assertFalse(res.resolved)
                self.assertEqual(res.outcome, outcome)
                payment.refresh_from_db()
                self.assertEqual(payment.status, Payment.Status.PENDING_VERIFICATION)

        # If Payment transitioned out of PENDING_VERIFICATION while RPC ran, lock re-check skips cleanly
        Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.REJECTED)
        # Keep in-memory `payment.status` stale as PENDING_VERIFICATION
        payment.status = Payment.Status.PENDING_VERIFICATION
        verifier_ok = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("25.00"))],
        )
        res_skipped = verify_crypto_payment(payment=payment, verifier=verifier_ok)
        self.assertFalse(res_skipped.resolved)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REJECTED)
