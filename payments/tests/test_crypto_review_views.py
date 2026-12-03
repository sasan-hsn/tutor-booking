from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, User
from accounts.tests.base import RoleTestCase
from notifications.models import Notification
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    TenantPaymentAccount,
)
from payments.providers.crypto_usdt import ReceiptOutcome, VerificationRoutingResult
from payments.services import create_topup_order
from wallet.models import LedgerEntry, Wallet


class TeacherCryptoReviewQueueViewTests(RoleTestCase):
    VALID_ADDR = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    TXHASH = "0x" + "aa" * 32

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

        cls.other_teacher_user = User.objects.create_user(
            username="crypto_view_other_teacher",
            email="crypto_view_other_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        cls.other_tenant = Tenant.objects.get(
            teacher_profile=cls.other_teacher_user.teacher_profile
        )
        cls.other_student = User.objects.create_user(
            username="crypto_view_student_2",
            email="crypto_view_student_2@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Bob",
            last_name="Buyer",
            is_email_verified=True,
        )
        cls.inactive_student = User.objects.create_user(
            username="crypto_view_inactive_student",
            email="crypto_view_inactive@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_active=False,
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()
        self.student_user.first_name = "Alice"
        self.student_user.last_name = "Crypto"
        self.student_user.email = "alice.crypto@example.com"
        self.student_user.save(update_fields=["first_name", "last_name", "email"])
        PaymentAddress.objects.get_or_create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDR,
            defaults={"status": PaymentAddress.Status.ACTIVE},
        )

    def _make_review_payment(
        self,
        *,
        tenant: Tenant | None = None,
        order: Order | None = None,
        claimed_by: User | None = None,
        amount: Decimal = Decimal("22.50"),
        review_reason: str = "overpayment",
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
            else f"bsc_usdt:{tx}:pending:{review_reason}"
        )
        return Payment.objects.create(
            tenant=tenant or self.tenant,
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

    def test_triage_endpoints_enforce_teacher_role_post_and_tenant_isolation(self):
        payment = self._make_review_payment(
            claimed_by=self.student_user,
            txhash="0x" + "b1" * 32,
        )
        other_payment = self._make_review_payment(
            tenant=self.other_tenant,
            claimed_by=self.student_user,
            txhash="0x" + "b2" * 32,
        )
        endpoint_names = [
            "payments:crypto_review_approve",
            "payments:crypto_review_assign",
            "payments:crypto_review_manual_credit",
            "payments:crypto_review_reverify",
            "payments:crypto_review_override",
            "payments:crypto_review_reject",
        ]
        for name in endpoint_names:
            url = reverse(name, args=[payment.id])
            self.assertEqual(self.anon_client.post(url, {}).status_code, 302)
            self.assertEqual(self.student_client.post(url, {}).status_code, 403)
            self.assertEqual(self.teacher_client.get(url).status_code, 405)

            other_url = reverse(name, args=[other_payment.id])
            self.assertEqual(self.teacher_client.post(other_url, {}).status_code, 404)

    def test_dashboard_displays_queue_even_when_ingestion_disabled_and_bscscan_link(
        self,
    ):
        TenantPaymentAccount.objects.update_or_create(
            tenant=self.tenant,
            provider="crypto_usdt",
            defaults={"ingestion_enabled": False},
        )
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("20.00"),
        )
        verified_tx = "0x" + "c1" * 32
        unasserted_tx = "0x" + "c2" * 32
        wrong_token_tx = "0x" + "c3" * 32
        self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("22.50"),
            review_reason="overpayment",
            txhash=verified_tx,
            log_index=0,
        )
        self._make_review_payment(
            order=None,
            claimed_by=None,
            amount=Decimal("30.00"),
            review_reason="unasserted",
            txhash=unasserted_tx,
            log_index=1,
            extra_meta={"unasserted": True},
        )
        self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("0.00"),
            review_reason="wrong_token",
            txhash=wrong_token_tx,
            log_index=None,
            extra_meta={"token_symbol": "BNB", "raw_amount": "50000000000000000"},
        )
        self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("20.00"),
            review_reason="auto_credit_disabled",
            txhash="0x" + "c5" * 32,
            log_index=0,
        )

        resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Deposits Needing Review", html)
        self.assertNotIn("Crypto Deposit Review Queue", html)
        self.assertIn("Alice Crypto", html)
        self.assertIn("Unclaimed Deposit", html)
        self.assertNotIn("Unassigned / Unasserted", html)
        self.assertIn("Manual Approval Required", html)
        self.assertNotIn("Auto Credit Disabled", html)
        self.assertIn(f"Order #{order.id}", html)
        self.assertIn("$22.50", html)
        self.assertIn("BNB", html)
        self.assertIn(f'href="https://bscscan.com/tx/{verified_tx}"', html)
        self.assertIn('target="_blank" rel="noopener noreferrer"', html)
        self.assertIn("Verified Dec 01, 2026 12:00", html)
        self.assertIn("btn-crypto-approve", html)
        self.assertIn("btn-crypto-assign", html)
        self.assertIn("btn-crypto-manual-credit", html)
        self.assertIn("btn-crypto-reject", html)

    def test_rpc_verification_pending_badge_uses_plain_english_copy(self):
        self._make_review_payment(
            order=None,
            claimed_by=self.student_user,
            amount=Decimal("0.00"),
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "c4" * 32,
            log_index=None,
        )
        resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("Waiting on Network Check", html)
        self.assertNotIn("RPC Verification Pending", html)
        self.assertNotIn("Rpc Verification Pending", html)

    @override_settings(BSC_SCAN_LAG_ALERT_MINUTES=15)
    def test_amber_rpc_outage_banner_displayed_on_failures_or_lag_even_when_queue_empty(
        self,
    ):
        # Healthy state -> no banner and empty crypto review section hidden
        state = BlockchainScanState.objects.create(
            provider="crypto_usdt",
            last_scanned_block=50_000_000,
            last_scanned_block_time=timezone.now() - timedelta(minutes=2),
            consecutive_failures=2,
        )
        resp_healthy = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertNotContains(resp_healthy, 'id="cryptoRpcOutageBanner"')
        self.assertNotContains(resp_healthy, 'id="financeCryptoReviewSection"')

        # consecutive_failures >= 3 -> calm banner shown with collapsed Technical details,
        # while empty queue section stays hidden
        state.consecutive_failures = 3
        state.last_error = "Secondary node 503"
        state.save(update_fields=["consecutive_failures", "last_error"])
        resp_fail = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertContains(resp_fail, 'id="cryptoRpcOutageBanner"')
        self.assertNotContains(resp_fail, 'id="financeCryptoReviewSection"')
        fail_html = resp_fail.content.decode("utf-8")
        self.assertIn("Automatic deposit check is temporarily delayed", fail_html)
        self.assertIn("student transfers are safe", fail_html)
        self.assertRegex(fail_html, r"<details(?![^>]*\bopen\b)[^>]*>")
        self.assertIn("<summary>Technical details</summary>", fail_html)
        self.assertIn("Secondary node 503", fail_html)
        self.assertIn("All caught up", fail_html)

        # Lag > 15m (even with 0 failures) -> banner still shown even when queue empty
        state.consecutive_failures = 0
        state.last_scanned_block_time = timezone.now() - timedelta(minutes=16)
        state.save(update_fields=["consecutive_failures", "last_scanned_block_time"])
        resp_lag = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertContains(resp_lag, 'id="cryptoRpcOutageBanner"')
        self.assertNotContains(resp_lag, 'id="financeCryptoReviewSection"')

    def test_1click_approve_and_blocked_states_via_views(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("20.00"),
        )
        valid_payment = self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("15.00"),
            review_reason="below_minimum",
            txhash="0x" + "d1" * 32,
            log_index=0,
        )
        pending_rpc = self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("0.00"),
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "d2" * 32,
            log_index=None,
        )
        wrong_token = self._make_review_payment(
            order=order,
            claimed_by=self.student_user,
            amount=Decimal("0.00"),
            review_reason="wrong_token",
            txhash="0x" + "d3" * 32,
            log_index=None,
        )

        # Blocked when verified_at is None or wrong_token
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_approve", args=[pending_rpc.id])
            ).status_code,
            400,
        )
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_approve", args=[wrong_token.id])
            ).status_code,
            400,
        )

        # Valid 1-click approve credits exact amount and returns refreshed partials
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.teacher_client.post(
                reverse("payments:crypto_review_approve", args=[valid_payment.id])
            )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["payment_status"], Payment.Status.COMPLETED)
        self.assertEqual(data["needs_action_count"], 2)
        self.assertIn("crypto_review_html", data)
        self.assertIn("overview_html", data)
        self.assertIn("ledger_html", data)
        self.assertNotIn(
            f'data-crypto-payment-id="{valid_payment.id}"',
            data["crypto_review_html"],
        )

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student_user)
        self.assertEqual(wallet.settled_balance, Decimal("15.00"))
        self.assertEqual(
            LedgerEntry.objects.filter(wallet=wallet).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.student_user,
                event_type=Notification.EventType.TOPUP_CREDITED,
            ).count(),
            1,
        )

        # Re-posting returns 409 Conflict
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_approve", args=[valid_payment.id])
            ).status_code,
            409,
        )

    def test_assign_manual_credit_reverify_override_and_reject_views(self):
        # 1. Assign Student & Credit
        unasserted = self._make_review_payment(
            order=None,
            claimed_by=None,
            amount=Decimal("40.00"),
            review_reason="unasserted",
            txhash="0x" + "e1" * 32,
            log_index=0,
        )
        # Inactive student rejected with 400
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_assign", args=[unasserted.id]),
                {"student": self.inactive_student.id},
            ).status_code,
            400,
        )
        with self.captureOnCommitCallbacks(execute=True):
            assign_resp = self.teacher_client.post(
                reverse("payments:crypto_review_assign", args=[unasserted.id]),
                {"student": self.other_student.id},
            )
        self.assertEqual(assign_resp.status_code, 200)
        self.assertEqual(
            Wallet.objects.get(
                tenant=self.tenant, user=self.other_student
            ).settled_balance,
            Decimal("40.00"),
        )

        # 2. Manual USD Credit (wrong_token)
        wrong_token = self._make_review_payment(
            order=None,
            claimed_by=None,
            amount=Decimal("0.00"),
            review_reason="wrong_token",
            txhash="0x" + "e2" * 32,
            log_index=None,
            extra_meta={"token_symbol": "BNB"},
        )
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_manual_credit", args=[wrong_token.id]),
                {"student": self.student_user.id, "amount": "0.00", "notes": "Note"},
            ).status_code,
            400,
        )
        with self.captureOnCommitCallbacks(execute=True):
            mc_resp = self.teacher_client.post(
                reverse("payments:crypto_review_manual_credit", args=[wrong_token.id]),
                {
                    "student": self.student_user.id,
                    "amount": "19.25",
                    "notes": "Converted BNB deposit",
                },
            )
        self.assertEqual(mc_resp.status_code, 200)
        self.assertEqual(
            Wallet.objects.get(
                tenant=self.tenant, user=self.student_user
            ).settled_balance,
            Decimal("19.25"),
        )

        # 3. Re-verify On-Chain & Audited Manual Override
        rpc_pending = self._make_review_payment(
            order=None,
            claimed_by=self.student_user,
            amount=Decimal("0.00"),
            review_reason="rpc_verification_pending",
            verified_at=None,
            txhash="0x" + "e3" * 32,
            log_index=None,
        )
        with patch(
            "payments.views.reverify_pending_crypto_deposit",
            return_value=VerificationRoutingResult(
                payment=rpc_pending,
                outcome=ReceiptOutcome.RPC_UNAVAILABLE,
                resolved=False,
            ),
        ):
            reverify_resp = self.teacher_client.post(
                reverse("payments:crypto_review_reverify", args=[rpc_pending.id])
            )
        self.assertEqual(reverify_resp.status_code, 503)
        reverify_err_data = reverify_resp.json()
        self.assertFalse(reverify_err_data["success"])
        self.assertIn("Approve Manually", reverify_err_data["error"])
        self.assertNotIn("Manual Override & Credit", reverify_err_data["error"])

        # Re-verify succeeds on-chain and updates partial with Approve & Credit
        def _fake_reverify_success(*, tenant, payment, admin_user):
            payment.gross_amount = Decimal("25.00")
            payment.net_amount = Decimal("25.00")
            payment.log_index = 1
            payment.external_id = f"bsc_usdt:{payment.txhash}:1"
            payment.raw_metadata = {
                "review_reason": "verified_on_chain",
                "verified_at": "2026-12-01T12:05:00+00:00",
            }
            payment.save()
            return VerificationRoutingResult(
                payment=payment,
                outcome=ReceiptOutcome.MATCHED_USDT,
                resolved=True,
            )

        with patch(
            "payments.views.reverify_pending_crypto_deposit",
            side_effect=_fake_reverify_success,
        ):
            reverify_ok = self.teacher_client.post(
                reverse("payments:crypto_review_reverify", args=[rpc_pending.id])
            )
        self.assertEqual(reverify_ok.status_code, 200)
        reverify_data = reverify_ok.json()
        self.assertTrue(reverify_data["success"])
        self.assertIn("btn-crypto-approve", reverify_data["crypto_review_html"])

        # Reset verified_at to None for Manual Override test
        rpc_pending.raw_metadata = {"review_reason": "rpc_verification_pending"}
        rpc_pending.gross_amount = Decimal("0.00")
        rpc_pending.net_amount = Decimal("0.00")
        rpc_pending.save(update_fields=["raw_metadata", "gross_amount", "net_amount"])

        with self.captureOnCommitCallbacks(execute=True):
            override_resp = self.teacher_client.post(
                reverse("payments:crypto_review_override", args=[rpc_pending.id]),
                {
                    "amount": "25.00",
                    "notes": "Confirmed on BscScan after 2h RPC outage",
                },
            )
        self.assertEqual(override_resp.status_code, 200)
        self.assertEqual(
            Wallet.objects.get(
                tenant=self.tenant, user=self.student_user
            ).settled_balance,
            Decimal("44.25"),
        )

        # 4. Reject
        open_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        to_reject = self._make_review_payment(
            order=open_order,
            claimed_by=self.student_user,
            amount=Decimal("10.00"),
            review_reason="underpayment",
            txhash="0x" + "e4" * 32,
            log_index=0,
        )
        self.assertEqual(
            self.teacher_client.post(
                reverse("payments:crypto_review_reject", args=[to_reject.id]),
                {"reason": ""},
            ).status_code,
            400,
        )
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            reject_resp = self.teacher_client.post(
                reverse("payments:crypto_review_reject", args=[to_reject.id]),
                {"reason": "Refunded off-platform"},
            )
        self.assertEqual(reject_resp.status_code, 200)
        to_reject.refresh_from_db()
        self.assertEqual(to_reject.status, Payment.Status.REJECTED)
        open_order.refresh_from_db()
        self.assertEqual(open_order.status, Order.Status.PENDING)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Refunded off-platform", mail.outbox[0].body)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.student_user,
                event_type=Notification.EventType.TOPUP_REJECTED,
                message__contains="Refunded off-platform",
            ).exists()
        )
