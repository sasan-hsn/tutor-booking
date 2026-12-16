from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from accounts.tests.base import RoleTestCase
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.services import create_topup_order


class StudentTxidSubmissionAndStatusViewsTests(RoleTestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    TXHASH = "0x" + "ab" * 32
    OTHER_TXHASH = "0x" + "cd" * 32

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)

        cls.other_teacher_user = User.objects.create_user(
            username="other_txid_view_teacher",
            email="other_txid_view_teacher@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        cls.other_tenant = Tenant.objects.get(
            teacher_profile=cls.other_teacher_user.teacher_profile
        )
        cls.other_student = User.objects.create_user(
            username="other_txid_view_student",
            email="other_txid_view_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.crypto_account = TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )
        TermsAcceptance.objects.create(
            user=self.other_student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

    def test_auth_role_csrf_and_terms_gate_enforced_on_txid_endpoints(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        submit_url = reverse(
            "wallet:student_topup_submit_txid", kwargs={"order_id": order.id}
        )
        late_url = reverse(
            "wallet:student_topup_submit_late_txid", kwargs={"order_id": order.id}
        )
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:pending:1",
            txhash=self.TXHASH,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        status_url = reverse(
            "wallet:student_topup_payment_status", kwargs={"payment_id": payment.id}
        )

        self.assertEqual(submit_url, f"/wallet/topup/{order.id}/submit-txid/")
        self.assertEqual(late_url, f"/wallet/topup/{order.id}/submit-late-txid/")
        self.assertEqual(status_url, f"/wallet/topup/payments/{payment.id}/status/")

        anon_client = self.client_class()
        self.assertEqual(
            anon_client.post(submit_url, {"txhash": self.TXHASH}).status_code, 302
        )
        self.assertEqual(
            anon_client.post(late_url, {"txhash": self.TXHASH}).status_code, 302
        )
        self.assertEqual(anon_client.get(status_url).status_code, 302)

        # Teacher role blocked with 403
        self.assertEqual(
            self.teacher_client.post(submit_url, {"txhash": self.TXHASH}).status_code,
            403,
        )
        self.assertEqual(
            self.teacher_client.post(late_url, {"txhash": self.TXHASH}).status_code,
            403,
        )
        self.assertEqual(self.teacher_client.get(status_url).status_code, 403)

        # CSRF enforced on POST
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.student_user)
        self.assertEqual(
            csrf_client.post(submit_url, {"txhash": self.TXHASH}).status_code, 403
        )
        self.assertEqual(
            csrf_client.post(late_url, {"txhash": self.TXHASH}).status_code, 403
        )

        # Terms Acceptance Gate enforced on POST
        TermsAcceptance.objects.filter(user=self.student_user).delete()
        for url in (submit_url, late_url):
            resp = self.student_client.post(
                url,
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(resp.json().get("error"), "terms_not_accepted")

    def test_submit_txid_normalizes_bscscan_url_validates_42char_address_and_caps_attempts(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
        )
        submit_url = reverse(
            "wallet:student_topup_submit_txid", kwargs={"order_id": order.id}
        )

        # 42-char wallet address produces specific hint without incrementing attempts
        addr_resp = self.student_client.post(
            submit_url,
            {"txhash": self.VALID_ADDRESS},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(addr_resp.status_code, 400)
        self.assertIn("wallet address", addr_resp.json()["error"].lower())
        order.refresh_from_db()
        self.assertEqual(order.txid_attempt_count, 0)

        # BscScan URL normalized and enqueues async verification on commit
        with (
            patch("payments.tasks.verify_txid_payment_task.delay") as mock_delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            ok_resp = self.student_client.post(
                submit_url,
                {
                    "txhash": f"https://bscscan.com/tx/{self.TXHASH.upper().replace('0X', '0x')}?tab=logs"
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(ok_resp.status_code, 200)
        data = ok_resp.json()
        self.assertTrue(data["success"])
        self.assertTrue(data["created"])
        self.assertEqual(data["payment_status"], Payment.Status.PENDING_VERIFICATION)
        self.assertEqual(data["txhash"], self.TXHASH)
        self.assertEqual(data["attempts_remaining"], 4)
        self.assertEqual(
            data["poll_url"],
            reverse(
                "wallet:student_topup_payment_status",
                kwargs={"payment_id": data["payment_id"]},
            ),
        )
        mock_delay.assert_called_once_with(data["payment_id"])

        # Different TXID while PENDING_VERIFICATION is in flight -> 409 Conflict
        conflict_resp = self.student_client.post(
            submit_url,
            {"txhash": self.OTHER_TXHASH},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(conflict_resp.status_code, 409)

        # Exhaust attempts -> 409 Conflict
        Payment.objects.filter(pk=data["payment_id"]).update(
            status=Payment.Status.FAILED
        )
        order.txid_attempt_count = 5
        order.save(update_fields=["txid_attempt_count"])
        cap_resp = self.student_client.post(
            submit_url,
            {"txhash": self.OTHER_TXHASH},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(cap_resp.status_code, 409)

    def test_submit_txid_rejects_when_ingestion_disabled_and_other_owner_or_tenant(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        submit_url = reverse(
            "wallet:student_topup_submit_txid", kwargs={"order_id": order.id}
        )

        # Other student -> 403
        other_client = self.client_class()
        other_client.force_login(self.other_student)
        self.assertEqual(
            other_client.post(
                submit_url,
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            ).status_code,
            403,
        )

        # Order from other tenant -> 403
        other_tenant_order = Order.objects.create(
            tenant=self.other_tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="other-tenant-order-txid",
            expires_at=timezone.now() + timedelta(hours=12),
        )
        self.assertEqual(
            self.student_client.post(
                reverse(
                    "wallet:student_topup_submit_txid",
                    kwargs={"order_id": other_tenant_order.id},
                ),
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            ).status_code,
            403,
        )

        # ingestion_enabled=False -> 409
        self.crypto_account.ingestion_enabled = False
        self.crypto_account.save(update_fields=["ingestion_enabled"])
        disabled_resp = self.student_client.post(
            submit_url,
            {"txhash": self.TXHASH},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(disabled_resp.status_code, 409)

    @override_settings(TXID_SUBMISSION_MAX_DAYS=2)
    def test_late_txid_endpoint_respects_config_window_and_blocks_parallel_in_flight(
        self,
    ):
        now = timezone.now()
        active_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        # Active unexpired PENDING order rejected on late endpoint
        self.assertEqual(
            self.student_client.post(
                reverse(
                    "wallet:student_topup_submit_late_txid",
                    kwargs={"order_id": active_order.id},
                ),
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            ).status_code,
            409,
        )

        # Expired 3 days ago (> overridden TXID_SUBMISSION_MAX_DAYS=2) rejected
        too_old_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="late-txid-too-old",
            expires_at=now - timedelta(days=3),
        )
        self.assertEqual(
            self.student_client.post(
                reverse(
                    "wallet:student_topup_submit_late_txid",
                    kwargs={"order_id": too_old_expired.id},
                ),
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            ).status_code,
            409,
        )

        # Expired 1 day ago (<= overridden TXID_SUBMISSION_MAX_DAYS=2) accepted on late endpoint,
        # but rejected on active submit-txid endpoint with 409
        recent_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="late-txid-recent",
            expires_at=now - timedelta(days=1),
        )
        self.assertEqual(
            self.student_client.post(
                reverse(
                    "wallet:student_topup_submit_txid",
                    kwargs={"order_id": recent_expired.id},
                ),
                {"txhash": self.TXHASH},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            ).status_code,
            409,
        )
        late_url = reverse(
            "wallet:student_topup_submit_late_txid",
            kwargs={"order_id": recent_expired.id},
        )
        resp = self.student_client.post(
            late_url,
            {"txhash": self.TXHASH},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json()["payment_status"], Payment.Status.PENDING_VERIFICATION
        )

        # Parallel late submission with a different TXID while PENDING_VERIFICATION is in flight -> 409
        parallel_resp = self.student_client.post(
            late_url,
            {"txhash": self.OTHER_TXHASH},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(parallel_resp.status_code, 409)

    def test_payment_status_endpoint_enforces_idor_and_returns_user_safe_statuses(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        order.txid_attempt_count = 2
        order.save(update_fields=["txid_attempt_count"])

        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:pending:1",
            txhash=self.TXHASH,
            gross_amount=Decimal("40.00"),
            net_amount=Decimal("40.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        status_url = reverse(
            "wallet:student_topup_payment_status", kwargs={"payment_id": payment.id}
        )

        # Other student receives 403
        other_client = self.client_class()
        other_client.force_login(self.other_student)
        self.assertEqual(other_client.get(status_url).status_code, 403)

        # Unasserted payment (order=None, claimed_by=None) cannot be queried by any student (403)
        unasserted = Payment.objects.create(
            tenant=self.tenant,
            order=None,
            claimed_by=None,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.OTHER_TXHASH}:0",
            txhash=self.OTHER_TXHASH,
            gross_amount=Decimal("40.00"),
            net_amount=Decimal("40.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
        )
        self.assertEqual(
            self.student_client.get(
                reverse(
                    "wallet:student_topup_payment_status",
                    kwargs={"payment_id": unasserted.id},
                )
            ).status_code,
            403,
        )

        # Other tenant payment receives 404
        other_tenant_payment = Payment.objects.create(
            tenant=self.other_tenant,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'9' * 64}:0",
            txhash="0x" + "9" * 64,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        self.assertEqual(
            self.student_client.get(
                reverse(
                    "wallet:student_topup_payment_status",
                    kwargs={"payment_id": other_tenant_payment.id},
                )
            ).status_code,
            404,
        )

        # Manual provider payment receives 404
        manual_payment = Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student_user,
            provider="manual",
            external_id="tenant_1:manual_testref",
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )
        self.assertEqual(
            self.student_client.get(
                reverse(
                    "wallet:student_topup_payment_status",
                    kwargs={"payment_id": manual_payment.id},
                )
            ).status_code,
            404,
        )

        # Owning student receives all 5 statuses with strictly user-safe messages
        cases = [
            (
                Payment.Status.PENDING_VERIFICATION,
                {},
                "verifying",
                "",
            ),
            (
                Payment.Status.NEEDS_REVIEW,
                {
                    "review_reason": "rpc_verification_pending",
                    "last_error": "internal-rpc-secret",
                },
                "queued for teacher review",
                "",
            ),
            (
                Payment.Status.COMPLETED,
                {},
                "40.00",
                "",
            ),
            (
                Payment.Status.FAILED,
                {
                    "failure_reason": "wrong_recipient",
                    "error_message": "raw stacktrace",
                },
                "receiving address",
                "receiving address",
            ),
            (
                Payment.Status.REJECTED,
                {"rejection_reason": "Duplicate transfer returned off-platform"},
                "Duplicate transfer returned off-platform",
                "Duplicate transfer returned off-platform",
            ),
        ]
        for target_status, meta, expected_msg_substr, expected_err_substr in cases:
            payment.status = target_status
            payment.raw_metadata = meta
            payment.save(update_fields=["status", "raw_metadata"])

            resp = self.student_client.get(status_url)
            self.assertEqual(resp.status_code, 200)
            payload = resp.json()
            self.assertTrue(payload["success"])
            self.assertEqual(payload["status"], target_status)
            self.assertEqual(payload["payment_status"], target_status)
            self.assertEqual(payload["attempts_remaining"], 3)
            self.assertIn(
                expected_msg_substr,
                (
                    payload["message"].lower()
                    if expected_msg_substr.islower()
                    else payload["message"]
                ),
            )
            self.assertNotIn("internal-rpc-secret", payload["message"])
            self.assertNotIn("raw stacktrace", payload["error_message"])
            if expected_err_substr:
                self.assertIn(expected_err_substr, payload["error_message"])
            else:
                self.assertEqual(payload["error_message"], "")


class StudentWalletModalAndTemplateTests(RoleTestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    TXHASH = "0x" + "ef" * 32

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.other_student = User.objects.create_user(
            username="other_wallet_tmpl_student",
            email="other_wallet_tmpl_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

    def test_wallet_renders_identical_phase1_modal_when_ingestion_disabled(self):
        # Even if an expired order exists, ingestion_enabled=False hides late TXID & TXID-first UI
        Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="phase1-expired-hidden",
            expires_at=timezone.now() - timedelta(days=1),
        )

        resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-ingestion-enabled="false"')
        self.assertContains(resp, 'id="showClaimFormBtn" disabled')
        self.assertNotContains(resp, 'id="topupWithdrawalFeeNote"')
        self.assertNotContains(resp, 'id="topupTxidForm"')
        self.assertNotContains(resp, 'id="showManualClaimFallbackBtn"')
        self.assertNotContains(resp, 'id="recentExpiredOrdersSection"')
        self.assertNotContains(resp, 'id="walletExpiredOrdersTab"')
        self.assertNotContains(resp, "Submit Late TXID")
        self.assertContains(resp, "Payment Method")
        self.assertContains(resp, "USDT (BNB Smart Chain &middot; BEP-20)")
        self.assertNotContains(resp, "coming soon")
        self.assertNotContains(resp, "Don't use USDT?")
        self.assertContains(resp, "Prefer another payment method?")
        self.assertContains(resp, "Message the teacher to coordinate an alternative")
        start_url = reverse(
            "chat:start_conversation",
            kwargs={"username": self.teacher_user.username},
        )
        self.assertContains(resp, f'href="{start_url}?draft=')
        self.assertContains(resp, "Minimum general wallet top-up: $20.00 USD.")
        self.assertNotContains(resp, "direct lesson and package checkouts start at")
        self.assertContains(resp, "Best direct rate")
        self.assertContains(resp, 'id="topUpModalLabel">Add Funds</h5>')
        self.assertNotContains(resp, "Add Funds (USDT BEP-20)")
        self.assertContains(resp, "Amount (USD)")
        self.assertContains(resp, 'id="copyTopupAmountBtn"')
        self.assertContains(resp, 'id="copyTopupAddressBtn"')
        self.assertContains(resp, 'id="topupModalDialog"')
        self.assertContains(resp, 'id="topupQrAmountSurface"')
        self.assertContains(resp, 'id="topupQrLockOverlay"')
        self.assertContains(resp, "BEP-20 Deposit Address")
        self.assertContains(resp, 'id="topupUsdtGuideToggleBtn"')
        self.assertContains(resp, "New to USDT? View step-by-step guide")
        self.assertContains(resp, 'id="topupUsdtGuidePanel"')
        self.assertContains(resp, "Open full guide in new tab")
        self.assertContains(resp, f'href="{reverse("portfolio:visual_guide")}"')
        self.assertNotContains(resp, "Prefer not to use USDT?")
        self.assertContains(resp, "Need help with your USDT transfer?")

        html = resp.content.decode("utf-8")
        self.assertLess(
            html.index('for="topupAmountInput"'),
            html.index('id="topupPaymentMethodLabel"'),
        )
        topup_modal_html = html[
            html.index('id="topUpModal"') : html.index('id="refundModal"')
        ]
        self.assertNotIn("modal-footer", topup_modal_html)

    def test_topup_modal_quick_pick_chips_respect_min_topup_amount(self):
        # Default min_topup_amount = 20.00 -> $20, $50, $100 chips enabled
        resp_default = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(resp_default.status_code, 200)
        self.assertContains(resp_default, 'data-amount="20.00"')
        self.assertContains(resp_default, 'data-amount="50.00"')
        self.assertContains(resp_default, 'data-amount="100.00"')
        self.assertContains(resp_default, "topup-step2-grid")

        # Raise min_topup_amount to 30.00 -> $20 chip omitted/not offered, $50 and $100 remain
        self.tenant.min_topup_amount = Decimal("30.00")
        self.tenant.save(update_fields=["min_topup_amount"])
        resp_higher = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(resp_higher.status_code, 200)
        self.assertNotContains(resp_higher, 'data-amount="20.00"')
        self.assertContains(resp_higher, 'data-amount="50.00"')
        self.assertContains(resp_higher, 'data-amount="100.00"')

    @override_settings(TXID_SUBMISSION_MAX_DAYS=5)
    def test_wallet_renders_txid_first_modal_and_eligible_expired_orders_when_ingestion_enabled(
        self,
    ):
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        now = timezone.now()

        # Eligible expired order (2 days ago, no COMPLETED/NEEDS_REVIEW payment)
        eligible_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="tmpl-eligible-expired",
            expires_at=now - timedelta(days=2),
        )
        # Eligible expired order with in-flight PENDING_VERIFICATION payment
        inflight_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("35.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="tmpl-inflight-expired",
            expires_at=now - timedelta(days=1),
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=inflight_expired,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:pending:inflight",
            txhash=self.TXHASH,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        # Excluded: expired > TXID_SUBMISSION_MAX_DAYS (6 days ago)
        too_old_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="tmpl-too-old-expired",
            expires_at=now - timedelta(days=6),
        )
        # Excluded: expired order already has NEEDS_REVIEW payment
        reviewed_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("45.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="tmpl-reviewed-expired",
            expires_at=now - timedelta(days=1),
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=reviewed_expired,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'3' * 64}:0",
            txhash="0x" + "3" * 64,
            gross_amount=Decimal("45.00"),
            net_amount=Decimal("45.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
        )
        # Excluded: other student's expired order
        other_student_expired = Order.objects.create(
            tenant=self.tenant,
            student=self.other_student,
            amount=Decimal("50.00"),
            currency="USD",
            status=Order.Status.EXPIRED,
            idempotency_key="tmpl-other-student-expired",
            expires_at=now - timedelta(days=1),
        )

        # Active PENDING order with PENDING_VERIFICATION payment in topupActiveOrderData
        active_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        active_tx = "0x" + "4" * 64
        active_payment = Payment.objects.create(
            tenant=self.tenant,
            order=active_order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{active_tx}:pending:active",
            txhash=active_tx,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )

        resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'data-ingestion-enabled="true"')
        self.assertContains(resp, 'id="topupWithdrawalFeeNote"')
        self.assertContains(resp, 'id="topupTxidForm"')
        self.assertContains(resp, "Transaction ID (TXID)")
        self.assertContains(resp, 'id="showManualClaimFallbackBtn"')
        self.assertContains(resp, "No TXID or sent via internal transfer?")
        self.assertContains(resp, "Submit manual confirmation")
        self.assertContains(resp, "topup-fallback-link")
        self.assertNotContains(resp, 'id="showClaimFormBtn"')
        # Receiving address still NOT exposed in initial HTML before BEP-20 ack
        self.assertNotContains(resp, self.VALID_ADDRESS)

        # Recent expired orders tab & pane render when eligible/inflight expired orders exist
        self.assertContains(resp, 'id="walletExpiredOrdersTab"')
        self.assertContains(resp, 'id="walletExpiredOrdersBadge"')
        self.assertContains(resp, 'id="recentExpiredOrdersSection"')
        html = resp.content.decode("utf-8")
        self.assertLess(
            html.index('id="walletRefundsPane"'),
            html.index('id="walletExpiredOrdersPane"'),
        )
        self.assertContains(resp, f"Order #{eligible_expired.id}")
        self.assertContains(resp, "Submit Late TXID")
        self.assertContains(resp, f"Order #{inflight_expired.id}")
        self.assertContains(resp, "View Verification Status")
        self.assertContains(resp, "btn btn-sm btn-outline-secondary")
        self.assertContains(resp, "Checking transfer")
        self.assertNotContains(resp, "Verifying TXID")
        self.assertContains(resp, "wallet-expired-orders-card")
        self.assertContains(resp, 'id="topupVerifyingMeta"')
        self.assertContains(resp, "text-break topup-txid-wrap")
        self.assertNotContains(resp, f"Order #{too_old_expired.id}")
        self.assertNotContains(resp, f"Order #{reviewed_expired.id}")
        self.assertNotContains(resp, f"Order #{other_student_expired.id}")

        # topupActiveOrderData carries active payment state for modal restoration
        import json
        import re

        match = re.search(
            r'<script id="topupActiveOrderData" type="application/json">(.*?)</script>',
            resp.content.decode("utf-8"),
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        active_payload = json.loads(match.group(1))
        self.assertTrue(active_payload["ingestion_enabled"])
        self.assertEqual(active_payload["payment_id"], active_payment.id)
        self.assertEqual(
            active_payload["payment_status"], Payment.Status.PENDING_VERIFICATION
        )
        self.assertEqual(active_payload["txhash"], active_tx)

    def test_change_amount_cancel_and_initiate_do_not_mutate_locked_pending_order(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{self.TXHASH}:pending:lock",
            txhash=self.TXHASH,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )

        # Cancel ("Change amount") is blocked with 409
        cancel_resp = self.student_client.post(
            reverse("wallet:student_topup_cancel", kwargs={"order_id": order.id}),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(cancel_resp.status_code, 409)

        # Re-initiating with a different amount reuses order without mutating Order.amount
        init_resp = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {"amount": "99.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(init_resp.status_code, 200)
        init_data = init_resp.json()
        self.assertTrue(init_data["reused"])
        self.assertEqual(init_data["order_id"], order.id)
        self.assertEqual(init_data["amount"], "25.00")
        order.refresh_from_db()
        self.assertEqual(order.amount, Decimal("25.00"))
