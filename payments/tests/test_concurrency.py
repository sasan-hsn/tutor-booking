import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from payments.exceptions import CryptoReviewConflictError, PayoutConflictError
from payments.models import Payment, PaymentAddress, Payout, TenantPaymentAccount
from payments.providers.crypto_usdt import (
    NEUTRAL_TXID_REPLAY_ERROR,
    approve_crypto_deposit,
    assign_and_credit_crypto_deposit,
    reject_crypto_deposit,
    submit_txid_for_order,
)
from payments.services import (
    cancel_payout_request,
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
)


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
