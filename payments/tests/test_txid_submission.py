from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from accounts.models import Tenant, User
from notifications.models import Notification
from payments.exceptions import TopupOrderConflictError
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.providers.crypto_usdt import submit_txid_for_order
from payments.services import create_topup_order, process_manual_topup
from wallet.models import Wallet
from wallet.tests.sentry_helpers import install_sentry_capture


class SubmitTxidForOrderTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    TXHASH = "0x" + "ab" * 32
    OTHER_TXHASH = "0x" + "cd" * 32

    def setUp(self):
        cache.clear()
        mail.outbox.clear()

        self.teacher = User.objects.create_user(
            username="teacher_txid_sub",
            email="teacher_txid_sub@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.other_teacher = User.objects.create_user(
            username="other_teacher_txid_sub",
            email="other_teacher_txid_sub@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_tenant = Tenant.objects.get(
            teacher_profile=self.other_teacher.teacher_profile
        )

        self.student = User.objects.create_user(
            username="student_txid_sub",
            email="student_txid_sub@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.other_student = User.objects.create_user(
            username="other_student_txid_sub",
            email="other_student_txid_sub@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Bob",
            is_email_verified=True,
        )

        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.account = TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
            config={
                "ingestion_enabled_at": (timezone.now() - timedelta(days=2)).isoformat()
            },
        )

    def test_creates_pending_verification_payment_and_increments_attempts(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        result = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=f"https://bscscan.com/tx/{self.TXHASH.upper().replace('0X', '0x')}?tab=logs",
        )
        self.assertTrue(result.created)
        self.assertFalse(result.idempotent_reuse)
        self.assertEqual(result.payment.status, Payment.Status.PENDING_VERIFICATION)
        self.assertEqual(result.payment.txhash, self.TXHASH)
        self.assertTrue(
            result.payment.external_id.startswith(f"bsc_usdt:{self.TXHASH}:pending:")
        )
        self.assertEqual(result.payment.order_id, order.id)
        self.assertEqual(result.payment.claimed_by_id, self.student.id)

        order.refresh_from_db()
        self.assertEqual(order.txid_attempt_count, 1)

    def test_enforces_ownership_and_order_window(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        with self.assertRaises(PermissionDenied):
            submit_txid_for_order(
                tenant=self.other_tenant,
                student=self.student,
                order=order,
                raw_txhash=self.TXHASH,
            )
        with self.assertRaises(PermissionDenied):
            submit_txid_for_order(
                tenant=self.tenant,
                student=self.other_student,
                order=order,
                raw_txhash=self.TXHASH,
            )

        # Recent EXPIRED order (<= 7 days) is allowed
        expired_recent = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="recent_expired_order",
            expires_at=timezone.now() - timedelta(days=3),
        )
        res = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=expired_recent,
            raw_txhash=self.TXHASH,
        )
        self.assertTrue(res.created)

        # Stale EXPIRED order (> 7 days) is rejected
        expired_old = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="old_expired_order",
            expires_at=timezone.now() - timedelta(days=8),
        )
        with self.assertRaises(TopupOrderConflictError):
            submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=expired_old,
                raw_txhash=self.OTHER_TXHASH,
            )

    def test_same_order_different_txhash_conflict_returns_409_error(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=self.TXHASH,
        )
        with self.assertRaises(TopupOrderConflictError) as ctx:
            submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=self.OTHER_TXHASH,
            )
        self.assertEqual(ctx.exception.status_code, 409)

    def test_same_student_same_order_idempotency_checked_before_attempt_cap(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        order.txid_attempt_count = 4
        order.save(update_fields=["txid_attempt_count"])

        # 5th attempt succeeds and reaches txid_attempt_count == 5
        first = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=self.TXHASH,
        )
        order.refresh_from_db()
        self.assertEqual(order.txid_attempt_count, 5)

        # Double-submitting the SAME non-FAILED txhash on attempt #5 stays idempotent,
        # including when the Order itself is COMPLETED or an EXPIRED order later ages past 7d!
        for payment_status, order_status, expires_delta in (
            (
                Payment.Status.PENDING_VERIFICATION,
                Order.Status.PENDING,
                timedelta(hours=24),
            ),
            (Payment.Status.NEEDS_REVIEW, Order.Status.PENDING, timedelta(hours=24)),
            (Payment.Status.COMPLETED, Order.Status.COMPLETED, timedelta(hours=24)),
            (Payment.Status.REJECTED, Order.Status.PENDING, timedelta(hours=24)),
            (Payment.Status.NEEDS_REVIEW, Order.Status.EXPIRED, -timedelta(days=10)),
        ):
            Payment.objects.filter(pk=first.payment.pk).update(status=payment_status)
            Order.objects.filter(pk=order.pk).update(
                status=order_status,
                expires_at=timezone.now() + expires_delta,
            )
            reused = submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=self.TXHASH,
            )
            self.assertFalse(reused.created)
            self.assertTrue(reused.idempotent_reuse)
            self.assertEqual(reused.payment.pk, first.payment.pk)
            order.refresh_from_db()
            self.assertEqual(order.txid_attempt_count, 5)

    def test_allows_retry_after_failed_and_blocks_past_attempt_cap(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        first = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=self.TXHASH,
        )
        first.payment.status = Payment.Status.FAILED
        first.payment.save(update_fields=["status"])

        retry = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=self.TXHASH,
        )
        self.assertTrue(retry.created)
        self.assertNotEqual(retry.payment.pk, first.payment.pk)
        order.refresh_from_db()
        self.assertEqual(order.txid_attempt_count, 2)

        # Exhaust cap
        retry.payment.status = Payment.Status.FAILED
        retry.payment.save(update_fields=["status"])
        order.txid_attempt_count = 5
        order.save(update_fields=["txid_attempt_count"])
        with self.assertRaises(TopupOrderConflictError):
            submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=self.TXHASH,
            )

    def test_cross_provider_anti_replay_commits_attempt_and_alert_for_foreign_and_manual(
        self,
    ):
        captured = install_sentry_capture(self)
        # Case 1: Phase 1 manual payment (case-insensitive :manual_{txhash} without txhash column)
        manual_payment = process_manual_topup(
            tenant=self.tenant,
            student=self.other_student,
            amount=Decimal("25.00"),
            reference_id=self.TXHASH.upper().replace("0X", "0x"),
            admin_user=self.teacher,
        )
        Payment.objects.filter(pk=manual_payment.pk).update(txhash=None)

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        mail.outbox.clear()

        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(ValidationError) as ctx:
                submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student,
                    order=order,
                    raw_txhash=self.TXHASH,
                )

        self.assertIn("Unable to verify this transaction", str(ctx.exception))
        self.assertNotIn("manual", str(ctx.exception).lower())
        self.assertNotIn(self.other_student.username, str(ctx.exception))

        # Incremented attempt count and security alert were NOT rolled back!
        order.refresh_from_db()
        self.assertEqual(order.txid_attempt_count, 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher,
                event_type=Notification.EventType.TOPUP_SECURITY_ALERT,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(
            any(ev.get("level") == "warning" for ev in captured),
            f"Expected Sentry warning event, got {captured}",
        )

    def test_same_user_cannot_replay_completed_or_rejected_txhash_on_different_order(
        self,
    ):
        order_1 = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=order_1,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:0",
            txhash=self.TXHASH,
            log_index=0,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        order_1.status = Order.Status.COMPLETED
        order_1.save(update_fields=["status"])

        order_2 = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(ValidationError):
                submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student,
                    order=order_2,
                    raw_txhash=self.TXHASH,
                )
        order_2.refresh_from_db()
        self.assertEqual(order_2.txid_attempt_count, 1)

        # Also rejected payment on order_1 cannot be replayed onto order_2
        rejected_tx = self.OTHER_TXHASH
        Payment.objects.create(
            tenant=self.tenant,
            order=order_1,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{rejected_tx}:0",
            txhash=rejected_tx,
            log_index=0,
            gross_amount=Decimal("25.00"),
            net_amount=Decimal("25.00"),
            currency="USD",
            status=Payment.Status.REJECTED,
        )
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(ValidationError):
                submit_txid_for_order(
                    tenant=self.tenant,
                    student=self.student,
                    order=order_2,
                    raw_txhash=rejected_tx,
                )
        order_2.refresh_from_db()
        self.assertEqual(order_2.txid_attempt_count, 2)

    @override_settings(AUTO_CREDIT_ENABLED=True)
    def test_binds_unasserted_needs_review_payment_and_evaluates_auto_credit(self):
        # Prior completed crypto_usdt payment so student passes first-deposit check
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
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("30.00"),
        )
        block_time = order.created_at + timedelta(minutes=2)
        unasserted = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:0",
            txhash=self.TXHASH,
            log_index=0,
            gross_amount=Decimal("30.00"),
            net_amount=Decimal("30.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={
                "unasserted": True,
                "verified_at": timezone.now().isoformat(),
                "block_time": block_time.isoformat(),
                "to_address": self.VALID_ADDRESS,
                "retired_address_deposit": False,
            },
        )

        with self.captureOnCommitCallbacks(execute=True):
            res = submit_txid_for_order(
                tenant=self.tenant,
                student=self.student,
                order=order,
                raw_txhash=self.TXHASH,
            )

        self.assertFalse(res.created)
        self.assertTrue(res.bound_unasserted)
        self.assertEqual(res.payment.pk, unasserted.pk)
        self.assertEqual(res.payment.status, Payment.Status.COMPLETED)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("30.00"))


class ConcurrentTxidSubmissionTests(TransactionTestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    TXHASH = "0x" + "ef" * 32

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_txid_conc",
            email="teacher_txid_conc@example.com",
            password="password123",
            role=User.Role.TEACHER,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)
        self.student_a = User.objects.create_user(
            username="student_a_conc",
            email="student_a_conc@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        self.student_b = User.objects.create_user(
            username="student_b_conc",
            email="student_b_conc@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_concurrent_submissions_of_same_txhash_by_two_students_allow_only_one(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from django.db import connections

        order_a = create_topup_order(
            tenant=self.tenant, student=self.student_a, amount=Decimal("25.00")
        )
        order_b = create_topup_order(
            tenant=self.tenant, student=self.student_b, amount=Decimal("25.00")
        )

        barrier = threading.Barrier(2)
        successes = []
        failures = []
        lock = threading.Lock()

        def _submit(student, order):
            try:
                barrier.wait(timeout=10.0)
                res = submit_txid_for_order(
                    tenant=self.tenant,
                    student=student,
                    order=order,
                    raw_txhash=self.TXHASH,
                )
                with lock:
                    successes.append(res)
            except Exception as exc:
                with lock:
                    failures.append(exc)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_submit, self.student_a, order_a),
                executor.submit(_submit, self.student_b, order_b),
            ]
            for f in as_completed(futures):
                f.result()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValidationError)
        self.assertEqual(
            Payment.objects.filter(provider="crypto_usdt", txhash=self.TXHASH).count(),
            1,
        )
