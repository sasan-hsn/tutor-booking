import io
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connections, transaction
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    Payout,
    TenantPaymentAccount,
)
from wallet.models import Wallet


class FinancialModelsSeamTestCase(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_sarah",
            password="testpassword",
            role=User.Role.TEACHER,
            first_name="Sarah",
            last_name="Connor",
        )
        self.teacher_profile = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher_profile)

        self.student_user = User.objects.create_user(
            username="student_john",
            password="testpassword",
            role=User.Role.STUDENT,
            first_name="John",
            last_name="Doe",
        )

        self.student_user2 = User.objects.create_user(
            username="student_kyle",
            password="testpassword",
            role=User.Role.STUDENT,
            first_name="Kyle",
            last_name="Reese",
        )

    # ---------------------------------------------------------
    # 1. Model Validation: Order min_topup_amount
    # ---------------------------------------------------------
    def test_order_min_topup_amount_validation(self):
        """Asserts amount >= tenant.min_topup_amount succeeds while lesser raises ValidationError."""
        valid_order = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=self.tenant.min_topup_amount,
            currency="USD",
            status="PENDING",
            idempotency_key="order_valid_min",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        # full_clean should succeed
        valid_order.full_clean()
        valid_order.save()

        # Lesser amount should raise ValidationError
        invalid_order = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=self.tenant.min_topup_amount - Decimal("0.01"),
            currency="USD",
            status="PENDING",
            idempotency_key="order_invalid_lesser",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ValidationError):
            invalid_order.full_clean()

    def test_order_claim_fields(self):
        """Asserts Order student claim fields persist accurately."""
        now = timezone.now()
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("50.00"),
            currency="USD",
            status="PENDING",
            idempotency_key="order_with_claim",
            expires_at=now + timedelta(hours=24),
            claimed_at=now,
            claimed_txhash="0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
            claimed_paid_at=now,
        )
        order.refresh_from_db()
        self.assertEqual(order.claimed_at, now)
        self.assertEqual(
            order.claimed_txhash,
            "0x1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef",
        )
        self.assertEqual(order.claimed_paid_at, now)

    # ---------------------------------------------------------
    # 2. Hardened Foreign Keys & Cascade Deletion Protection
    # ---------------------------------------------------------
    def test_hardened_fk_protection_user_deletion(self):
        """Calling user.delete() on a user with Wallet, Order, or Payment raises ProtectedError."""
        # Test Wallet protection
        Wallet.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            currency="USD",
            settled_balance=Decimal("100.00"),
        )
        with self.assertRaises(ProtectedError):
            self.student_user.delete()

        # Test Order protection
        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user2,
            amount=Decimal("25.00"),
            currency="USD",
            status="PENDING",
            idempotency_key="order_fk_protect",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ProtectedError):
            self.student_user2.delete()

        # Test Payment protection on claimed_by
        user_claimer = User.objects.create_user(
            username="student_claimer", password="testpassword", role=User.Role.STUDENT
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=user_claimer,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_fk_test",
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status="COMPLETED",
        )
        with self.assertRaises(ProtectedError):
            user_claimer.delete()

    def test_hardened_fk_protection_teacher_profile_and_tenant_deletion(self):
        """ProtectedError on teacher_profile.delete() and tenant.delete()."""
        # Attempting to delete teacher_profile when tenant references it
        with self.assertRaises(ProtectedError):
            self.teacher_profile.delete()

        # Creating an entity referencing tenant (e.g. TenantPaymentAccount)
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="manual",
            ingestion_enabled=False,
        )
        with self.assertRaises(ProtectedError):
            self.tenant.delete()

    # ---------------------------------------------------------
    # 3. Unique Constraints
    # ---------------------------------------------------------
    def test_payment_address_global_uniqueness(self):
        """Duplicate (provider, address) raises IntegrityError across all tenants."""
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0x1111111111111111111111111111111111111111",
            status="ACTIVE",
        )

        # Create another teacher and tenant
        user2 = User.objects.create_user(
            username="teacher2", password="testpassword", role=User.Role.TEACHER
        )
        tenant2 = Tenant.objects.get(teacher_profile=user2.teacher_profile)

        # Attempting to register the same address for tenant2 must raise IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PaymentAddress.objects.create(
                    tenant=tenant2,
                    provider="crypto_usdt",
                    address="0x1111111111111111111111111111111111111111",
                    status="ACTIVE",
                )

    def test_terms_acceptance_uniqueness(self):
        """TermsAcceptance uniqueness on (user, tenant, version) - duplicate fails, new version succeeds."""
        TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            version="2026.1",
            ip_address="127.0.0.1",
        )

        # Duplicate version raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TermsAcceptance.objects.create(
                    tenant=self.tenant,
                    user=self.student_user,
                    version="2026.1",
                    ip_address="192.168.1.1",
                )

        # New version succeeds
        v2 = TermsAcceptance.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            version="2026.2",
            ip_address="127.0.0.1",
        )
        self.assertEqual(v2.version, "2026.2")

    def test_wallet_uniqueness(self):
        """UniqueConstraint on (tenant, user, currency) for Wallet."""
        Wallet.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            currency="USD",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.create(
                    tenant=self.tenant,
                    user=self.student_user,
                    currency="USD",
                )

    def test_tenant_payment_account_uniqueness(self):
        """UniqueConstraint on (tenant, provider) for TenantPaymentAccount."""
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="manual",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TenantPaymentAccount.objects.create(
                    tenant=self.tenant,
                    provider="manual",
                )

    def test_payout_partial_uniqueness_on_external_ref(self):
        """Multiple NULL external_ref allowed, duplicate non-null raises IntegrityError."""
        # Multiple NULL external_ref
        p1 = Payout.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            provider="crypto_usdt",
            destination="0xabcdef123456",
            external_ref=None,
            amount_gross=Decimal("50.00"),
            amount_net=Decimal("50.00"),
            status="PENDING_CONFIRMATION",
        )
        p2 = Payout.objects.create(
            tenant=self.tenant,
            student=self.student_user2,
            provider="crypto_usdt",
            destination="0x789012345678",
            external_ref=None,
            amount_gross=Decimal("30.00"),
            amount_net=Decimal("30.00"),
            status="PENDING_CONFIRMATION",
        )
        self.assertIsNone(p1.external_ref)
        self.assertIsNone(p2.external_ref)

        # Non-null external_ref
        Payout.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            provider="crypto_usdt",
            destination="0xabcdef123456",
            external_ref="tx_hash_12345",
            amount_gross=Decimal("50.00"),
            amount_net=Decimal("50.00"),
            status="COMPLETED",
        )

        # Duplicate non-null external_ref on same provider raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Payout.objects.create(
                    tenant=self.tenant,
                    student=self.student_user2,
                    provider="crypto_usdt",
                    destination="0x999999999999",
                    external_ref="tx_hash_12345",
                    amount_gross=Decimal("40.00"),
                    amount_net=Decimal("40.00"),
                    status="COMPLETED",
                )

    # ---------------------------------------------------------
    # 4. Partial Active Address Constraint
    # ---------------------------------------------------------
    def test_partial_active_address_constraint(self):
        """Only 1 ACTIVE address per (tenant, provider), multiple RETIRED allowed."""
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0xaddr_active_1",
            status="ACTIVE",
        )

        # Second ACTIVE address for same tenant and provider fails
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PaymentAddress.objects.create(
                    tenant=self.tenant,
                    provider="crypto_usdt",
                    address="0xaddr_active_2",
                    status="ACTIVE",
                )

        # Multiple RETIRED addresses are allowed
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0xaddr_retired_1",
            status="RETIRED",
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0xaddr_retired_2",
            status="RETIRED",
        )
        self.assertEqual(
            PaymentAddress.objects.filter(tenant=self.tenant, status="RETIRED").count(),
            2,
        )

    # ---------------------------------------------------------
    # 5. Balance Check Constraints
    # ---------------------------------------------------------
    def test_wallet_balance_check_constraints(self):
        """Reserved cannot exceed settled, and neither can be negative."""
        # Valid wallet
        wallet = Wallet.objects.create(
            tenant=self.tenant,
            user=self.student_user,
            currency="USD",
            settled_balance=Decimal("50.00"),
            reserved_balance=Decimal("20.00"),
        )
        self.assertEqual(wallet.available_balance, Decimal("30.00"))

        # Test reserved > settled raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.create(
                    tenant=self.tenant,
                    user=self.student_user2,
                    currency="USD",
                    settled_balance=Decimal("50.00"),
                    reserved_balance=Decimal("60.00"),
                )

        # Test negative settled_balance raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.create(
                    tenant=self.tenant,
                    user=self.student_user2,
                    currency="USD",
                    settled_balance=Decimal("-10.00"),
                    reserved_balance=Decimal("0.00"),
                )

        # Test negative reserved_balance raises IntegrityError
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Wallet.objects.create(
                    tenant=self.tenant,
                    user=self.student_user2,
                    currency="USD",
                    settled_balance=Decimal("10.00"),
                    reserved_balance=Decimal("-5.00"),
                )

    # ---------------------------------------------------------
    # 6. PR 6 Additive Crypto Schema & Partial Unique Constraints
    # ---------------------------------------------------------
    def _assert_duplicate_payment_rejected(
        self,
        *,
        txhash: str,
        status: str,
        external_id: str,
        log_index=None,
        claimed_by=None,
    ) -> None:
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Payment.objects.create(
                    tenant=self.tenant,
                    claimed_by=claimed_by or self.student_user,
                    provider="crypto_usdt",
                    external_id=external_id,
                    txhash=txhash,
                    log_index=log_index,
                    gross_amount=Decimal("20.00"),
                    net_amount=Decimal("20.00"),
                    status=status,
                )

    def test_payment_rejected_status_and_additive_fields_defaults(self):
        """New Payment and Order fields default safely for zero-downtime compatibility."""
        self.assertEqual(Payment.Status.REJECTED, "REJECTED")
        self.assertEqual(Payment.Status.REJECTED.label, "Rejected")

        order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="order_txid_attempt_default",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        self.assertEqual(order.txid_attempt_count, 0)

        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_additive_defaults",
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        payment.refresh_from_db()
        self.assertIsNone(payment.txhash)
        self.assertIsNone(payment.log_index)
        self.assertIsNone(payment.reviewed_by)
        self.assertIsNone(payment.reviewed_at)

        reviewed_at = timezone.now()
        txhash = "0x" + "a" * 64
        reviewed_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=f"  {txhash.upper()}  ",
            log_index=0,
            reviewed_by=self.teacher_user,
            reviewed_at=reviewed_at,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.REJECTED,
        )
        reviewed_payment.refresh_from_db()
        self.assertEqual(reviewed_payment.txhash, txhash)
        self.assertEqual(reviewed_payment.log_index, 0)
        self.assertEqual(reviewed_payment.reviewed_by, self.teacher_user)
        self.assertEqual(reviewed_payment.reviewed_at, reviewed_at)
        self.assertEqual(reviewed_payment.status, Payment.Status.REJECTED)

        # Model-level normalization also turns blank txhash into None and blocks case duplicates
        blank_tx_payment = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_blank_txhash",
            txhash="   ",
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            status=Payment.Status.COMPLETED,
        )
        self.assertIsNone(blank_tx_payment.txhash)

        self._assert_duplicate_payment_rejected(
            txhash=txhash.upper(),
            log_index=0,
            status=Payment.Status.COMPLETED,
            external_id=f"bsc_usdt:{txhash}:0:upper_dup",
        )

    def test_payment_reviewed_by_uses_protect_on_delete_and_integrity_passes(self):
        """Deleting a user referenced by Payment.reviewed_by raises ProtectedError."""
        reviewer = User.objects.create_user(
            username="reviewer_protect_user",
            password="testpassword",
            role=User.Role.TEACHER,
        )
        txhash = "0x" + "b" * 64
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            reviewed_by=reviewer,
            reviewed_at=timezone.now(),
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.REJECTED,
        )
        BlockchainScanState.objects.create(
            provider="crypto_usdt", last_scanned_block=100
        )
        with self.assertRaises(ProtectedError):
            reviewer.delete()

        out = io.StringIO()
        call_command("verify_database_integrity", check_media=False, stdout=out)
        self.assertIn("PASSED", out.getvalue())

    def test_payment_partial_unique_constraint_pending_txhash(self):
        """
        unique_payment_active_txhash_pending blocks duplicate (provider, txhash)
        when log_index IS NULL for all non-FAILED statuses (including REJECTED),
        while permitting retries after FAILED, NULL txhash rows, and distinct providers.
        """
        active_statuses = (
            Payment.Status.PENDING_VERIFICATION,
            Payment.Status.NEEDS_REVIEW,
            Payment.Status.COMPLETED,
            Payment.Status.REJECTED,
        )
        tx_active = "0x" + "1" * 64
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_active}:pending:1",
            txhash=tx_active,
            log_index=None,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )

        for dup_status in active_statuses:
            with self.subTest(dup_status=dup_status):
                self._assert_duplicate_payment_rejected(
                    txhash=tx_active,
                    status=dup_status,
                    claimed_by=self.student_user2,
                    external_id=f"bsc_usdt:{tx_active}:pending:dup:{dup_status}",
                )

        tx_rejected = "0x" + "2" * 64
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_rejected}:pending:rejected",
            txhash=tx_rejected,
            log_index=None,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.REJECTED,
        )
        for blocked_status in active_statuses:
            with self.subTest(rejected_blocks=blocked_status):
                self._assert_duplicate_payment_rejected(
                    txhash=tx_rejected,
                    status=blocked_status,
                    claimed_by=self.student_user2,
                    external_id=f"bsc_usdt:{tx_rejected}:pending:after:{blocked_status}",
                )

        # Multiple FAILED rows + one subsequent active row are allowed
        tx_retry = "0x" + "3" * 64
        for idx in range(2):
            Payment.objects.create(
                tenant=self.tenant,
                claimed_by=self.student_user,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{tx_retry}:pending:fail:{idx}",
                txhash=tx_retry,
                log_index=None,
                gross_amount=Decimal("0.00"),
                net_amount=Decimal("0.00"),
                status=Payment.Status.FAILED,
            )
        active_retry = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_retry}:pending:active",
            txhash=tx_retry,
            log_index=None,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.PENDING_VERIFICATION,
        )
        self.assertEqual(active_retry.status, Payment.Status.PENDING_VERIFICATION)

        # Different provider does not trip the per-provider constraint
        manual_row = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="manual",
            external_id=f"tenant_{self.tenant.id}:manual_{tx_active}",
            txhash=tx_active,
            log_index=None,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.COMPLETED,
        )
        self.assertEqual(manual_row.provider, "manual")

        # Multiple NULL txhash rows are allowed
        for idx in range(2):
            Payment.objects.create(
                tenant=self.tenant,
                claimed_by=self.student_user,
                provider="manual",
                external_id=f"tenant_{self.tenant.id}:manual_null_{idx}",
                txhash=None,
                log_index=None,
                gross_amount=Decimal("20.00"),
                net_amount=Decimal("20.00"),
                status=Payment.Status.COMPLETED,
            )

    def test_payment_partial_unique_constraint_txhash_log_index(self):
        """
        unique_payment_active_txhash_log_index blocks duplicate (provider, txhash, log_index)
        for non-FAILED statuses (including REJECTED), while allowing distinct log_index
        values for batch transactions and retries after FAILED.
        """
        tx_batch = "0x" + "4" * 64
        p0 = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_batch}:0",
            txhash=tx_batch,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            status=Payment.Status.NEEDS_REVIEW,
        )
        p1 = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user2,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_batch}:1",
            txhash=tx_batch,
            log_index=1,
            gross_amount=Decimal("30.00"),
            net_amount=Decimal("30.00"),
            status=Payment.Status.COMPLETED,
        )
        p2 = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user2,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_batch}:2",
            txhash=tx_batch,
            log_index=2,
            gross_amount=Decimal("15.00"),
            net_amount=Decimal("15.00"),
            status=Payment.Status.REJECTED,
        )
        self.assertEqual([p0.log_index, p1.log_index, p2.log_index], [0, 1, 2])

        for log_idx, dup_status in (
            (0, Payment.Status.COMPLETED),
            (1, Payment.Status.NEEDS_REVIEW),
            (2, Payment.Status.NEEDS_REVIEW),
            (2, Payment.Status.REJECTED),
        ):
            with self.subTest(log_idx=log_idx, dup_status=dup_status):
                self._assert_duplicate_payment_rejected(
                    txhash=tx_batch,
                    log_index=log_idx,
                    status=dup_status,
                    external_id=f"bsc_usdt:{tx_batch}:{log_idx}:dup:{dup_status}",
                )

        # FAILED row with log_index allows retry with same (provider, txhash, log_index)
        tx_fail_log = "0x" + "5" * 64
        for idx in range(2):
            Payment.objects.create(
                tenant=self.tenant,
                claimed_by=self.student_user,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{tx_fail_log}:0:fail{idx}",
                txhash=tx_fail_log,
                log_index=0,
                gross_amount=Decimal("0.00"),
                net_amount=Decimal("0.00"),
                status=Payment.Status.FAILED,
            )
        recovered = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{tx_fail_log}:0",
            txhash=tx_fail_log,
            log_index=0,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            status=Payment.Status.NEEDS_REVIEW,
        )
        self.assertEqual(recovered.status, Payment.Status.NEEDS_REVIEW)

    def test_blockchain_scan_state_model(self):
        """BlockchainScanState stores per-provider scan checkpoints and lease state."""
        state = BlockchainScanState.objects.create(provider="crypto_usdt")
        state.refresh_from_db()
        self.assertEqual(state.pk, "crypto_usdt")
        self.assertEqual(state.last_scanned_block, 0)
        self.assertIsNone(state.last_scanned_block_time)
        self.assertIsNotNone(state.last_scanned_at)
        self.assertIsNone(state.locked_until)
        self.assertEqual(state.last_error, "")
        self.assertEqual(state.consecutive_failures, 0)

        now = timezone.now()
        state.last_scanned_block = 45_000_000
        state.last_scanned_block_time = now
        state.locked_until = now + timedelta(seconds=90)
        state.last_error = "temporary timeout"
        state.consecutive_failures = 2
        state.save()
        state.refresh_from_db()

        self.assertEqual(state.last_scanned_block, 45_000_000)
        self.assertEqual(state.last_scanned_block_time, now)
        self.assertEqual(state.locked_until, now + timedelta(seconds=90))
        self.assertEqual(state.last_error, "temporary timeout")
        self.assertEqual(state.consecutive_failures, 2)


class PaymentPartialConstraintConcurrencyTests(TransactionTestCase):
    """Multi-threaded PostgreSQL tests proving partial UniqueConstraints block races."""

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_partial_conc",
            password="testpassword",
            role=User.Role.TEACHER,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student = User.objects.create_user(
            username="student_partial_conc",
            password="testpassword",
            role=User.Role.STUDENT,
        )

    def _run_concurrent_inserts(self, *, txhash: str, log_index=None, status: str):
        num_threads = 5
        barrier = threading.Barrier(num_threads)
        created = []
        errors = []
        lock = threading.Lock()

        def _worker(idx: int):
            try:
                barrier.wait(timeout=10.0)
                ext_suffix = (
                    f"{log_index}:{idx}" if log_index is not None else f"pending:{idx}"
                )
                payment = Payment.objects.create(
                    tenant=self.tenant,
                    claimed_by=self.student,
                    provider="crypto_usdt",
                    external_id=f"bsc_usdt:{txhash}:{ext_suffix}",
                    txhash=txhash,
                    log_index=log_index,
                    gross_amount=Decimal("20.00"),
                    net_amount=Decimal("20.00"),
                    status=status,
                )
                with lock:
                    created.append(payment.pk)
            except Exception as exc:
                with lock:
                    errors.append(exc)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(_worker, idx) for idx in range(num_threads)]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(len(created), 1, f"Expected 1 winner, got {len(created)}")
        self.assertEqual(len(errors), 4, f"Expected 4 failures, got {len(errors)}")
        for exc in errors:
            self.assertIsInstance(exc, IntegrityError)

    def test_concurrent_pending_txhash_insert_race_allows_single_winner(self):
        txhash = "0x" + "6" * 64
        self._run_concurrent_inserts(
            txhash=txhash,
            log_index=None,
            status=Payment.Status.PENDING_VERIFICATION,
        )
        self.assertEqual(
            Payment.objects.filter(provider="crypto_usdt", txhash=txhash).count(),
            1,
        )

    def test_concurrent_log_index_insert_race_allows_single_winner(self):
        txhash = "0x" + "7" * 64
        self._run_concurrent_inserts(
            txhash=txhash,
            log_index=0,
            status=Payment.Status.NEEDS_REVIEW,
        )
        self.assertEqual(
            Payment.objects.filter(
                provider="crypto_usdt", txhash=txhash, log_index=0
            ).count(),
            1,
        )
