import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from payments.exceptions import (
    CryptoReviewConflictError,
    PayoutConflictError,
    TopupOrderConflictError,
)
from payments.models import Order, Payment, PaymentAddress, Payout, TenantPaymentAccount
from payments.providers.crypto_usdt import (
    NEUTRAL_TXID_REPLAY_ERROR,
    TRANSFER_TOPIC0,
    BscRpcClient,
    BscTransferVerifier,
    approve_crypto_deposit,
    assign_and_credit_crypto_deposit,
    process_txid_verification,
    reject_crypto_deposit,
    scan_finalized_blocks,
    submit_txid_for_order,
)
from payments.providers.crypto_usdt.rpc import pad_topic_address
from payments.services import (
    cancel_payout_request,
    cancel_pending_topup_order,
    create_payout_request,
    create_topup_order,
    mark_payout_processing,
    verify_and_reserve_payout,
)
from wallet.models import LedgerEntry, Wallet
from wallet.services import (
    compute_expected_balances,
    credit_wallet,
    get_or_create_wallet,
    reserve_funds,
)
from wallet.tasks import reconcile_wallet_balances_task


class ConcurrentPayoutCancelVsProcessingTests(TransactionTestCase):
    """
    Multi-threaded PostgreSQL concurrency suite verifying that concurrent execution
    of student cancellation and teacher mark_payout_processing produces deterministic
    outcomes with no orphaned holds or deadlocks.
    """

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_conc_test",
            password="testpassword",
            role=User.Role.TEACHER,
            email="teacher_conc@example.com",
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)

        self.student = User.objects.create_user(
            username="student_conc_test",
            password="testpassword",
            role=User.Role.STUDENT,
            email="student_conc@example.com",
            first_name="Jane",
        )

        self.wallet = get_or_create_wallet(
            tenant=self.tenant,
            user=self.student,
            currency="USD",
        )

        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("50.00"),
            idempotency_key="setup-credit-conc-50",
            reference_id="ref-conc-50",
            description="Initial top-up for concurrency tests",
        )

        self.payout = create_payout_request(
            tenant=self.tenant,
            student=self.student,
            amount_gross=Decimal("25.00"),
            destination="0x71C8000000000000000000000000000000000000",
        )

        # Transition to REQUESTED with PAYOUT_HOLD
        verify_and_reserve_payout(
            tenant=self.tenant,
            payout=self.payout,
            raw_token=self.payout.raw_token,
        )

    def test_concurrent_cancel_vs_processing_race(self):
        """
        Thread A calls cancel_payout_request while Thread B calls mark_payout_processing.
        Exactly one operation must succeed, the other must fail with PayoutConflictError (HTTP 409).
        The final payout status and wallet balances must remain completely consistent with no orphaned holds.
        """
        num_threads = 2
        barrier = threading.Barrier(num_threads)

        cancel_results = []
        processing_results = []
        cancel_exceptions = []
        processing_exceptions = []
        lock = threading.Lock()

        def _student_cancel_worker():
            try:
                barrier.wait(timeout=10.0)
                # Fetch fresh payout instance to simulate independent worker thread
                payout = Payout.objects.get(pk=self.payout.pk)
                res = cancel_payout_request(
                    tenant=self.tenant,
                    payout=payout,
                    user=self.student,
                )
                with lock:
                    cancel_results.append(res)
            except Exception as exc:
                with lock:
                    cancel_exceptions.append(exc)
            finally:
                connections.close_all()

        def _teacher_processing_worker():
            try:
                barrier.wait(timeout=10.0)
                # Fetch fresh payout instance to simulate independent worker thread
                payout = Payout.objects.get(pk=self.payout.pk)
                res = mark_payout_processing(
                    tenant=self.tenant,
                    payout=payout,
                    admin_user=self.teacher,
                )
                with lock:
                    processing_results.append(res)
            except Exception as exc:
                with lock:
                    processing_exceptions.append(exc)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_student_cancel_worker),
                executor.submit(_teacher_processing_worker),
            ]
            for future in as_completed(futures):
                future.result()

        total_successes = len(cancel_results) + len(processing_results)
        total_failures = len(cancel_exceptions) + len(processing_exceptions)

        # Exactly 1 succeeds, exactly 1 fails
        self.assertEqual(
            total_successes,
            1,
            f"Expected exactly 1 success, got {total_successes} (cancel={len(cancel_results)}, proc={len(processing_results)})",
        )
        self.assertEqual(
            total_failures,
            1,
            f"Expected exactly 1 failure, got {total_failures} (cancel_err={cancel_exceptions}, proc_err={processing_exceptions})",
        )

        all_exceptions = cancel_exceptions + processing_exceptions
        for exc in all_exceptions:
            self.assertIsInstance(
                exc,
                PayoutConflictError,
                f"Failure should be PayoutConflictError, got {type(exc).__name__}: {exc}",
            )
            self.assertEqual(exc.status_code, 409)

        # Validate database state determinism
        self.payout.refresh_from_db()
        self.wallet.refresh_from_db()

        if len(cancel_results) == 1:
            # Student cancellation won the race
            self.assertEqual(self.payout.status, Payout.Status.CANCELLED)
            self.assertEqual(self.wallet.settled_balance, Decimal("50.00"))
            self.assertEqual(self.wallet.reserved_balance, Decimal("0.00"))
            self.assertEqual(self.wallet.available_balance, Decimal("50.00"))
            self.assertEqual(
                LedgerEntry.objects.filter(
                    wallet=self.wallet,
                    entry_type=LedgerEntry.EntryType.PAYOUT_RELEASE,
                ).count(),
                1,
            )
        else:
            # Teacher mark_processing won the race
            self.assertEqual(self.payout.status, Payout.Status.PROCESSING)
            self.assertEqual(self.wallet.settled_balance, Decimal("50.00"))
            self.assertEqual(self.wallet.reserved_balance, Decimal("25.00"))
            self.assertEqual(self.wallet.available_balance, Decimal("25.00"))
            self.assertEqual(
                LedgerEntry.objects.filter(
                    wallet=self.wallet,
                    entry_type=LedgerEntry.EntryType.PAYOUT_RELEASE,
                ).count(),
                0,
            )

        # Ledger entries must exactly match expected balances
        expected = compute_expected_balances(self.wallet)
        self.assertEqual(self.wallet.settled_balance, expected.expected_settled)
        self.assertEqual(self.wallet.reserved_balance, expected.expected_reserved)


class ConcurrentCryptoTriageTests(TransactionTestCase):
    """
    Real PostgreSQL concurrency tests for crypto deposit review triage races:
    1. Student unasserted TXID submission vs Teacher Assign Student & Credit.
    2. Simultaneous Teacher Approve & Credit vs Reject on the same NEEDS_REVIEW payment.
    """

    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_crypto_conc",
            password="testpassword",
            role=User.Role.TEACHER,
            email="teacher_crypto_conc@example.com",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student_a = User.objects.create_user(
            username="student_a_crypto_conc",
            password="testpassword",
            role=User.Role.STUDENT,
            email="student_a_conc@example.com",
            first_name="Alice",
        )
        self.student_b = User.objects.create_user(
            username="student_b_crypto_conc",
            password="testpassword",
            role=User.Role.STUDENT,
            email="student_b_conc@example.com",
            first_name="Bob",
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )

    @override_settings(AUTO_CREDIT_ENABLED=False)
    def test_concurrent_student_unasserted_claim_vs_teacher_assign_race(self):
        txhash = "0x" + "9a" * 32
        now = timezone.now()
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("30.00"),
        )
        unasserted = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("30.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("30.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={
                "review_reason": "unasserted",
                "unasserted": True,
                "verified_at": now.isoformat(),
                "block_time": now.isoformat(),
                "to_address": self.VALID_ADDRESS,
            },
        )

        barrier = threading.Barrier(2)
        student_results = []
        teacher_results = []
        student_exceptions = []
        teacher_exceptions = []
        lock = threading.Lock()

        def _student_claim():
            try:
                barrier.wait(timeout=10.0)
                fresh_order = order.__class__.objects.get(pk=order.pk)
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student_a,
                    order=fresh_order,
                    raw_txhash=txhash,
                )
                with lock:
                    student_results.append(res)
            except Exception as exc:
                with lock:
                    student_exceptions.append(exc)
            finally:
                connections.close_all()

        def _teacher_assign():
            try:
                barrier.wait(timeout=10.0)
                fresh_payment = Payment.objects.get(pk=unasserted.pk)
                res = assign_and_credit_crypto_deposit(
                    tenant=self.tenant,
                    payment=fresh_payment,
                    student=self.student_b,
                    admin_user=self.teacher,
                )
                with lock:
                    teacher_results.append(res)
            except Exception as exc:
                with lock:
                    teacher_exceptions.append(exc)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_student_claim),
                executor.submit(_teacher_assign),
            ]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(len(student_results) + len(teacher_results), 1)
        self.assertEqual(len(student_exceptions) + len(teacher_exceptions), 1)

        unasserted.refresh_from_db()
        if len(teacher_results) == 1:
            self.assertEqual(unasserted.status, Payment.Status.COMPLETED)
            self.assertEqual(unasserted.claimed_by_id, self.student_b.id)
            self.assertIsNone(unasserted.order_id)
            self.assertIsInstance(student_exceptions[0], ValidationError)
            self.assertEqual(student_exceptions[0].message, NEUTRAL_TXID_REPLAY_ERROR)
            wallet_b = Wallet.objects.get(tenant=self.tenant, user=self.student_b)
            self.assertEqual(wallet_b.settled_balance, Decimal("30.00"))
            self.assertFalse(
                Wallet.objects.filter(tenant=self.tenant, user=self.student_a).exists()
            )
        else:
            self.assertEqual(unasserted.status, Payment.Status.NEEDS_REVIEW)
            self.assertEqual(unasserted.claimed_by_id, self.student_a.id)
            self.assertEqual(unasserted.order_id, order.id)
            self.assertIsInstance(teacher_exceptions[0], CryptoReviewConflictError)
            self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_concurrent_approve_vs_reject_produces_single_winner_and_409_conflict(self):
        txhash = "0x" + "9b" * 32
        now = timezone.now()
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
        )
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("20.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={
                "review_reason": "underpayment",
                "verified_at": now.isoformat(),
            },
        )

        barrier = threading.Barrier(2)
        successes = []
        conflicts = []
        lock = threading.Lock()

        def _approve():
            try:
                barrier.wait(timeout=10.0)
                res = approve_crypto_deposit(
                    tenant=self.tenant,
                    payment=Payment.objects.get(pk=payment.pk),
                    admin_user=self.teacher,
                )
                with lock:
                    successes.append(res.status)
            except CryptoReviewConflictError as exc:
                with lock:
                    conflicts.append(exc)
            finally:
                connections.close_all()

        def _reject():
            try:
                barrier.wait(timeout=10.0)
                res = reject_crypto_deposit(
                    tenant=self.tenant,
                    payment=Payment.objects.get(pk=payment.pk),
                    reason="Concurrent reject",
                    admin_user=self.teacher,
                )
                with lock:
                    successes.append(res.status)
            except CryptoReviewConflictError as exc:
                with lock:
                    conflicts.append(exc)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(_approve), executor.submit(_reject)]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].status_code, 409)
        payment.refresh_from_db()
        if successes[0] == Payment.Status.COMPLETED:
            self.assertEqual(payment.status, Payment.Status.COMPLETED)
            self.assertEqual(
                Wallet.objects.get(
                    tenant=self.tenant, user=self.student_a
                ).settled_balance,
                Decimal("20.00"),
            )
            self.assertEqual(LedgerEntry.objects.count(), 1)
        else:
            self.assertEqual(payment.status, Payment.Status.REJECTED)
            self.assertEqual(LedgerEntry.objects.count(), 0)

    def test_concurrent_duplicate_txid_submissions_on_different_orders_and_students(
        self,
    ):
        """
        Thread A (student_a on order_a) and Thread B (student_b on order_b) submit
        the exact same TXID concurrently behind a threading.Barrier.
        PostgreSQL partial unique constraint `unique_payment_active_txhash_pending`
        must permit exactly 1 active Payment row and reject the other cleanly with
        NEUTRAL_TXID_REPLAY_ERROR.
        """
        txhash = "0x" + "9c" * 32
        order_a = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
        )
        order_b = create_topup_order(
            tenant=self.tenant,
            student=self.student_b,
            amount=Decimal("25.00"),
        )

        barrier = threading.Barrier(2)
        successes = []
        rejections = []
        unexpected_errors = []
        lock = threading.Lock()

        def _submit(student, order):
            try:
                barrier.wait(timeout=10.0)
                fresh_order = Order.objects.get(pk=order.pk)
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=student,
                    order=fresh_order,
                    raw_txhash=txhash,
                )
                with lock:
                    successes.append((student.id, res.payment.id))
            except ValidationError as exc:
                with lock:
                    rejections.append((student.id, exc))
            except Exception as exc:  # pragma: no cover - assertion catches
                with lock:
                    unexpected_errors.append(exc)
            finally:
                connection.close()

        with patch("payments.tasks.safe_enqueue_txid_verification", return_value=False):
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [
                    executor.submit(_submit, self.student_a, order_a),
                    executor.submit(_submit, self.student_b, order_b),
                ]
                for future in as_completed(futures):
                    future.result()

        self.assertEqual(unexpected_errors, [])
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(rejections), 1)
        self.assertEqual(rejections[0][1].message, NEUTRAL_TXID_REPLAY_ERROR)

        active_payments = Payment.objects.filter(
            provider="crypto_usdt", txhash=txhash
        ).exclude(status=Payment.Status.FAILED)
        self.assertEqual(active_payments.count(), 1)
        winner_student_id, winner_payment_id = successes[0]
        winner = active_payments.get()
        self.assertEqual(winner.id, winner_payment_id)
        self.assertEqual(winner.claimed_by_id, winner_student_id)
        self.assertEqual(winner.status, Payment.Status.PENDING_VERIFICATION)

        order_a.refresh_from_db()
        order_b.refresh_from_db()
        self.assertEqual(order_a.txid_attempt_count, 1)
        self.assertEqual(order_b.txid_attempt_count, 1)

        # Verify DB partial unique constraint allows another row ONLY after FAILED
        with self.assertRaises(IntegrityError):
            Payment.objects.create(
                tenant=self.tenant,
                order=order_a,
                claimed_by=self.student_a,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{txhash}:pending:raw-dup",
                txhash=txhash,
                log_index=None,
                gross_amount=Decimal("0.00"),
                fee_amount=Decimal("0.00"),
                net_amount=Decimal("0.00"),
                currency="USD",
                status=Payment.Status.PENDING_VERIFICATION,
            )

        winner.status = Payment.Status.FAILED
        winner.save(update_fields=["status"])
        retry_row = Payment.objects.create(
            tenant=self.tenant,
            order=order_a,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:after-fail",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        self.assertEqual(retry_row.status, Payment.Status.PENDING_VERIFICATION)

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_concurrent_student_unasserted_claim_vs_teacher_assign_auto_credit_yields_single_credit(
        self,
    ):
        """
        With AUTO_CREDIT_ENABLED=True and a prior completed deposit, simultaneous
        student unasserted TXID claim and teacher Assign Student & Credit race
        under select_for_update() must yield exactly 1 credit and zero double-credits.
        """
        txhash = "0x" + "9f" * 32
        now = timezone.now()
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id="bsc_usdt:prior-race:0",
            txhash="0x" + "1e" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
            completed_at=now - timedelta(days=1),
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("30.00"),
        )
        unasserted = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("30.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("30.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={
                "review_reason": "unasserted",
                "unasserted": True,
                "verified_at": now.isoformat(),
                "block_time": (order.created_at + timedelta(seconds=5)).isoformat(),
                "to_address": self.VALID_ADDRESS,
            },
        )

        barrier = threading.Barrier(2)
        student_results = []
        teacher_results = []
        student_exceptions = []
        teacher_exceptions = []
        lock = threading.Lock()

        def _student_claim():
            try:
                barrier.wait(timeout=10.0)
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student_a,
                    order=Order.objects.get(pk=order.pk),
                    raw_txhash=txhash,
                )
                with lock:
                    student_results.append(res)
            except Exception as exc:
                with lock:
                    student_exceptions.append(exc)
            finally:
                connection.close()

        def _teacher_assign():
            try:
                barrier.wait(timeout=10.0)
                res = assign_and_credit_crypto_deposit(
                    tenant=self.tenant,
                    payment=Payment.objects.get(pk=unasserted.pk),
                    student=self.student_b,
                    admin_user=self.teacher,
                )
                with lock:
                    teacher_results.append(res)
            except Exception as exc:
                with lock:
                    teacher_exceptions.append(exc)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            for future in as_completed(
                [executor.submit(_student_claim), executor.submit(_teacher_assign)]
            ):
                future.result()

        self.assertEqual(len(student_results) + len(teacher_results), 1)
        self.assertEqual(len(student_exceptions) + len(teacher_exceptions), 1)
        unasserted.refresh_from_db()
        self.assertEqual(unasserted.status, Payment.Status.COMPLETED)
        self.assertEqual(LedgerEntry.objects.count(), 1)
        total_credited = sum(
            w.settled_balance for w in Wallet.objects.filter(tenant=self.tenant)
        )
        self.assertEqual(total_credited, Decimal("30.00"))
        self.assertEqual(reconcile_wallet_balances_task(), 0)


def _run_barrier_workers(worker_fns):
    barrier = threading.Barrier(len(worker_fns))
    unexpected_errors = []
    lock = threading.Lock()

    def _wrapped(fn):
        try:
            barrier.wait(timeout=10.0)
            fn()
        except Exception as exc:  # pragma: no cover
            with lock:
                unexpected_errors.append(exc)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=len(worker_fns)) as executor:
        for future in as_completed(
            [executor.submit(_wrapped, fn) for fn in worker_fns]
        ):
            future.result()
    return unexpected_errors


class ConcurrentCryptoBatchAndDeadlockTests(TransactionTestCase):
    """
    Multi-threaded PostgreSQL tests verifying:
    1. Concurrent batch multi-transfer splitting between verification and sweeper.
    2. Order -> Payment -> Wallet deadlock freedom under simultaneous auto-credit,
       order cancellation, and wallet reserve operations.
    3. Immutable LedgerEntry trigger & wallet_settled_gte_reserved invariants.
    """

    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    SENDER_ADDRESS = "0x1111111111111111111111111111111111111111"
    USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
    PRIMARY_URL = "https://primary.bsc.local"
    SECONDARY_URL = "https://secondary.bsc.local"

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_batch_conc",
            password="testpassword",
            role=User.Role.TEACHER,
            email="teacher_batch_conc@example.com",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.student_a = User.objects.create_user(
            username="student_a_batch_conc",
            password="testpassword",
            role=User.Role.STUDENT,
            email="student_a_batch@example.com",
            first_name="Alice",
        )
        self.student_b = User.objects.create_user(
            username="student_b_batch_conc",
            password="testpassword",
            role=User.Role.STUDENT,
            email="student_b_batch@example.com",
            first_name="Bob",
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )

    def _build_verifier_and_client(
        self,
        *,
        txhash: str,
        logs: list[dict],
        tx_block: int = 50_000_000,
        safe_block: int = 50_000_010,
        block_time=None,
    ) -> tuple[BscRpcClient, BscTransferVerifier]:
        ts = int((block_time or timezone.now()).timestamp())
        block_hash = "0x" + "cd" * 32

        def transport(url, payload, timeout):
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
                        "result": {"number": hex(safe_block + 20)},
                    }
                if tag == hex(tx_block) or tag == hex(tx_block - 1):
                    return {
                        "jsonrpc": "2.0",
                        "id": payload["id"],
                        "result": {
                            "number": tag,
                            "hash": block_hash,
                            "timestamp": hex(ts),
                        },
                    }
                return {"jsonrpc": "2.0", "id": payload["id"], "result": None}
            if method == "eth_getLogs":
                enriched = []
                for entry in logs:
                    item = dict(entry)
                    item.setdefault("transactionHash", txhash)
                    item.setdefault("blockNumber", hex(tx_block))
                    enriched.append(item)
                return {"jsonrpc": "2.0", "id": payload["id"], "result": enriched}
            if method == "eth_getTransactionReceipt":
                return {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "blockNumber": hex(tx_block),
                        "blockHash": block_hash,
                        "status": "0x1",
                        "logs": logs,
                    },
                }
            raise AssertionError(f"Unexpected RPC method: {method}")

        client = BscRpcClient(
            primary_url=self.PRIMARY_URL,
            secondary_url=self.SECONDARY_URL,
            transport=transport,
        )
        return client, BscTransferVerifier(client=client)

    def _make_usdt_log(self, *, log_index: int, usd_amount: str) -> dict:
        raw_val = int(Decimal(usd_amount) * (Decimal(10) ** 18))
        return {
            "logIndex": hex(log_index),
            "address": self.USDT_CONTRACT,
            "topics": [
                TRANSFER_TOPIC0,
                pad_topic_address(self.SENDER_ADDRESS),
                pad_topic_address(self.VALID_ADDRESS),
            ],
            "data": "0x" + f"{raw_val:064x}",
            "removed": False,
        }

    @override_settings(AUTO_CREDIT_ENABLED=False, BSC_INITIAL_LOOKBACK_BLOCKS=10)
    def test_concurrent_batch_multi_transfer_splitting_and_triage_invariants(self):
        """
        Thread A verifies a student-submitted batch TXID containing 2 USDT Transfer logs
        ($20.00 at log_index=0 and $30.00 at log_index=1) while Thread B simultaneously
        runs scan_finalized_blocks over the same block range behind a Barrier.
        Must split into exactly 2 NEEDS_REVIEW rows (log_index 0 and 1) with zero
        duplicates or IntegrityError crashes, then concurrent teacher triage + wallet
        reserve operations must preserve LedgerEntry immutability and
        wallet_settled_gte_reserved invariants.
        """
        txhash = "0x" + "9d" * 32
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("20.00"),
        )
        pending_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:batch",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        logs = [
            self._make_usdt_log(log_index=0, usd_amount="20.00"),
            self._make_usdt_log(log_index=1, usd_amount="30.00"),
        ]
        client, verifier = self._build_verifier_and_client(
            txhash=txhash,
            logs=logs,
        )

        errors = _run_barrier_workers(
            [
                lambda: process_txid_verification(
                    payment_id=pending_payment.id, verifier=verifier
                ),
                lambda: scan_finalized_blocks(client=client, verifier=verifier),
            ]
        )

        self.assertEqual(errors, [])
        split_rows = list(
            Payment.objects.filter(provider="crypto_usdt", txhash=txhash).order_by(
                "log_index"
            )
        )
        self.assertEqual(len(split_rows), 2)
        self.assertEqual([r.log_index for r in split_rows], [0, 1])
        self.assertEqual(
            [r.net_amount for r in split_rows], [Decimal("20.00"), Decimal("30.00")]
        )
        self.assertEqual(
            [r.status for r in split_rows],
            [Payment.Status.NEEDS_REVIEW, Payment.Status.NEEDS_REVIEW],
        )
        self.assertEqual(
            [r.external_id for r in split_rows],
            [f"bsc_usdt:{txhash}:0", f"bsc_usdt:{txhash}:1"],
        )

        # Now concurrently triage both split rows (approve for student_a, assign for student_b)
        triage_errors = _run_barrier_workers(
            [
                lambda: approve_crypto_deposit(
                    tenant=self.tenant,
                    payment=Payment.objects.get(pk=split_rows[0].pk),
                    admin_user=self.teacher,
                ),
                lambda: assign_and_credit_crypto_deposit(
                    tenant=self.tenant,
                    payment=Payment.objects.get(pk=split_rows[1].pk),
                    student=self.student_b,
                    admin_user=self.teacher,
                ),
            ]
        )

        self.assertEqual(triage_errors, [])
        wallet_a = Wallet.objects.get(tenant=self.tenant, user=self.student_a)
        wallet_b = Wallet.objects.get(tenant=self.tenant, user=self.student_b)
        self.assertEqual(wallet_a.settled_balance, Decimal("20.00"))
        self.assertEqual(wallet_b.settled_balance, Decimal("30.00"))
        self.assertEqual(reconcile_wallet_balances_task(), 0)

        # Verify LedgerEntry immutability trigger & wallet_settled_gte_reserved constraint
        entry = LedgerEntry.objects.filter(wallet=wallet_a).first()
        self.assertIsNotNone(entry)
        with self.assertRaises(Exception):
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE wallet_ledgerentry SET amount = 999.00 WHERE id = %s",
                    [entry.id],
                )
        with self.assertRaises(IntegrityError):
            Wallet.objects.filter(pk=wallet_a.pk).update(
                reserved_balance=Decimal("25.00")
            )

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_order_payment_wallet_lock_order_deadlock_freedom(self):
        """
        Verify Order -> Payment -> Wallet lock hierarchy produces zero deadlocks when
        auto-credit verification, order cancellation, and wallet reserve_funds run
        concurrently across threads behind a Barrier.
        """
        txhash = "0x" + "9e" * 32
        # Prior completed deposit so student_a passes first-deposit gate
        Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id="bsc_usdt:prior:0",
            txhash="0x" + "1f" * 32,
            log_index=0,
            gross_amount=Decimal("20.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
            completed_at=timezone.now(),
        )
        wallet_a = get_or_create_wallet(self.tenant, self.student_a)
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet_a,
            amount=Decimal("20.00"),
            idempotency_key="prior-credit-deadlock-test",
            reference_id="prior-ref",
            description="Prior deposit",
        )

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_a,
            amount=Decimal("25.00"),
        )
        pending_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_a,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:pending:locktest",
            txhash=txhash,
            log_index=None,
            gross_amount=Decimal("0.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        _, verifier = self._build_verifier_and_client(
            txhash=txhash,
            logs=[self._make_usdt_log(log_index=0, usd_amount="25.00")],
            block_time=order.created_at + timedelta(seconds=5),
        )

        cancel_outcomes = []
        lock = threading.Lock()

        def _cancel_order():
            try:
                cancel_pending_topup_order(
                    tenant=self.tenant,
                    student=self.student_a,
                    order=Order.objects.get(pk=order.pk),
                )
                with lock:
                    cancel_outcomes.append("cancelled")
            except TopupOrderConflictError:
                with lock:
                    cancel_outcomes.append("conflict_409")

        unexpected_errors = _run_barrier_workers(
            [
                lambda: process_txid_verification(
                    payment_id=pending_payment.id, verifier=verifier
                ),
                _cancel_order,
                lambda: reserve_funds(
                    tenant=self.tenant,
                    wallet=Wallet.objects.get(pk=wallet_a.pk),
                    amount=Decimal("10.00"),
                    idempotency_key="deadlock-test-reserve-10",
                    reference_id="booking_deadlock_1",
                    description="Concurrent booking hold",
                ),
            ]
        )

        self.assertEqual(unexpected_errors, [])
        # Active PENDING_VERIFICATION/COMPLETED payment blocks cancellation cleanly
        self.assertEqual(cancel_outcomes, ["conflict_409"])

        pending_payment.refresh_from_db()
        order.refresh_from_db()
        wallet_a.refresh_from_db()
        self.assertEqual(pending_payment.status, Payment.Status.COMPLETED)
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(wallet_a.settled_balance, Decimal("45.00"))
        self.assertEqual(wallet_a.reserved_balance, Decimal("10.00"))
        self.assertGreaterEqual(wallet_a.settled_balance, wallet_a.reserved_balance)
        self.assertEqual(reconcile_wallet_balances_task(), 0)
