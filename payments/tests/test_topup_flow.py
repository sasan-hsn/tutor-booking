import base64
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from accounts.tests.base import RoleTestCase
from notifications.models import Notification
from payments.exceptions import TopupOrderConflictError
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from payments.services import (
    cancel_pending_topup_order,
    create_topup_order,
    submit_topup_claim,
)


class SubmitTopupClaimServiceTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        cache.clear()
        mail.outbox.clear()

        self.teacher_user = User.objects.create_user(
            username="teacher_claim_svc",
            email="teacher_claim_svc@example.com",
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
            username="other_teacher_claim_svc",
            email="other_teacher_claim_svc@example.com",
            password="password123",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_tenant = Tenant.objects.get(
            teacher_profile=self.other_teacher_user.teacher_profile
        )

        self.student_user = User.objects.create_user(
            username="student_claim_svc",
            email="student_claim_svc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            last_name="Student",
            is_email_verified=True,
        )
        self.other_student = User.objects.create_user(
            username="other_student_claim_svc",
            email="other_student_claim_svc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

    def test_submit_topup_claim_sets_claim_fields_notification_and_email(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        custom_paid_at = timezone.now() - timedelta(minutes=15)

        with self.captureOnCommitCallbacks(execute=True):
            claimed = submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
                txhash="  0xdeadbeef1234  ",
                paid_at=custom_paid_at,
            )

        order.refresh_from_db()
        self.assertEqual(claimed.pk, order.pk)
        self.assertIsNotNone(order.claimed_at)
        self.assertEqual(order.claimed_txhash, "0xdeadbeef1234")
        self.assertEqual(order.claimed_paid_at, custom_paid_at)

        notif = Notification.objects.get(
            recipient=self.teacher_user,
            event_type=Notification.EventType.TOPUP_CLAIM_SUBMITTED,
        )
        self.assertEqual(notif.actor, self.student_user)
        self.assertEqual(
            notif.action_url,
            f"{reverse('payments:teacher_finance')}?claim_id={order.id}",
        )
        self.assertEqual(notif.metadata.get("order_id"), order.id)
        self.assertIn("40.00", notif.message)
        self.assertIn("Alice Student", notif.message)

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, [self.teacher_user.email])
        self.assertIn("40.00", sent.body)
        self.assertIn("0xdeadbeef1234", sent.body)

    def test_submit_topup_claim_defaults_paid_at_when_omitted(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        before = timezone.now()
        with self.captureOnCommitCallbacks(execute=True):
            claimed = submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
            )
        after = timezone.now()

        self.assertIsNotNone(claimed.claimed_at)
        self.assertIsNotNone(claimed.claimed_paid_at)
        self.assertEqual(claimed.claimed_txhash, "")
        self.assertGreaterEqual(claimed.claimed_paid_at, before)
        self.assertLessEqual(claimed.claimed_paid_at, after)

    def test_submit_topup_claim_rejects_wrong_student_and_wrong_tenant(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )

        with self.assertRaises(PermissionDenied):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.other_student,
                order=order,
                txhash="0x1111",
            )

        with self.assertRaises(PermissionDenied):
            submit_topup_claim(
                tenant=self.other_tenant,
                student=self.student_user,
                order=order,
                txhash="0x1111",
            )

        order.refresh_from_db()
        self.assertIsNone(order.claimed_at)
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_submit_topup_claim_rejects_duplicate_claim(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
                txhash="0xfirst",
            )

        with self.assertRaises(ValidationError):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
                txhash="0xsecond",
            )

        order.refresh_from_db()
        self.assertEqual(order.claimed_txhash, "0xfirst")
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_submit_topup_claim_rejects_expired_and_completed_orders(self):
        expired_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="claim-expired-key",
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        with self.assertRaises(ValidationError):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=expired_order,
            )

        completed_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.COMPLETED,
            idempotency_key="claim-completed-key",
            expires_at=timezone.now() + timedelta(hours=12),
            completed_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=completed_order,
            )

        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_cancel_pending_topup_order_transitions_unclaimed_order_to_cancelled(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        cancelled = cancel_pending_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            order=order,
        )
        order.refresh_from_db()
        self.assertEqual(cancelled.status, Order.Status.CANCELLED)
        self.assertEqual(order.status, Order.Status.CANCELLED)

        # Creating a new order now creates a fresh order with the corrected amount
        replacement = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("50.00"),
        )
        self.assertNotEqual(replacement.pk, order.pk)
        self.assertEqual(replacement.amount, Decimal("50.00"))

    def test_cancel_pending_topup_order_rejects_claimed_wrong_owner_and_non_pending(
        self,
    ):
        claimed_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("30.00"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=claimed_order,
                txhash="0xclaimed",
            )

        with self.assertRaises(ValidationError):
            cancel_pending_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                order=claimed_order,
            )

        unclaimed_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("35.00"),
        )
        with self.assertRaises(PermissionDenied):
            cancel_pending_topup_order(
                tenant=self.tenant,
                student=self.other_student,
                order=unclaimed_order,
            )
        with self.assertRaises(PermissionDenied):
            cancel_pending_topup_order(
                tenant=self.other_tenant,
                student=self.student_user,
                order=unclaimed_order,
            )

        completed_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
            currency="USD",
            status=Order.Status.COMPLETED,
            idempotency_key="cancel-completed-key",
            expires_at=timezone.now() + timedelta(hours=12),
            completed_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            cancel_pending_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                order=completed_order,
            )

    def test_order_guards_block_cancel_and_claim_when_active_crypto_payment_exists(
        self,
    ):
        for payment_status in (
            Payment.Status.PENDING_VERIFICATION,
            Payment.Status.NEEDS_REVIEW,
            Payment.Status.COMPLETED,
        ):
            order = create_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("30.00"),
            )
            txhash = f"0x{payment_status.lower().encode().hex():0<64}"[:66]
            Payment.objects.create(
                tenant=self.tenant,
                order=order,
                claimed_by=self.student_user,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{txhash}:pending:{order.id}",
                txhash=txhash,
                gross_amount=Decimal("30.00"),
                net_amount=Decimal("30.00"),
                currency="USD",
                status=payment_status,
            )
            self.assertIsNone(order.claimed_at)

            with self.assertRaises(TopupOrderConflictError):
                cancel_pending_topup_order(
                    tenant=self.tenant,
                    student=self.student_user,
                    order=order,
                )
            with self.assertRaises(TopupOrderConflictError):
                submit_topup_claim(
                    tenant=self.tenant,
                    student=self.student_user,
                    order=order,
                    txhash="0xmanualfallback",
                )

            # Move order out of PENDING so create_topup_order creates a fresh one next iteration
            order.status = Order.Status.CANCELLED
            order.save(update_fields=["status"])

    def test_order_guards_allow_cancel_and_claim_when_only_failed_or_rejected_payment_exists(
        self,
    ):
        for payment_status in (Payment.Status.FAILED, Payment.Status.REJECTED):
            order = create_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("30.00"),
            )
            txhash = f"0x{payment_status.lower().encode().hex():0<64}"[:66]
            Payment.objects.create(
                tenant=self.tenant,
                order=order,
                claimed_by=self.student_user,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{txhash}:pending:{order.id}",
                txhash=txhash,
                gross_amount=Decimal("0.00"),
                net_amount=Decimal("0.00"),
                currency="USD",
                status=payment_status,
            )

            cancelled = cancel_pending_topup_order(
                tenant=self.tenant,
                student=self.student_user,
                order=order,
            )
            self.assertEqual(cancelled.status, Order.Status.CANCELLED)

        claimable_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("32.00"),
        )
        Payment.objects.create(
            tenant=self.tenant,
            order=claimable_order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'f' * 64}:pending:{claimable_order.id}",
            txhash="0x" + "f" * 64,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.FAILED,
        )
        with self.captureOnCommitCallbacks(execute=True):
            claimed = submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=claimable_order,
                txhash="0xmanualclaim",
            )
        self.assertIsNotNone(claimed.claimed_at)

    def test_build_topup_order_payload_includes_ingestion_and_safe_payment_state(self):
        from zoneinfo import ZoneInfo

        from payments.services import build_topup_order_payload

        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        tz = ZoneInfo("UTC")

        # Phase 1 default: ingestion_enabled=False, no crypto payment
        payload_off = build_topup_order_payload(order, self.tenant, tz)
        self.assertFalse(payload_off["ingestion_enabled"])
        self.assertIsNone(payload_off["payment_id"])
        self.assertIsNone(payload_off["payment_status"])
        self.assertEqual(payload_off["txhash"], "")
        self.assertEqual(payload_off["attempts_remaining"], 5)
        self.assertEqual(payload_off["poll_url"], "")
        self.assertEqual(payload_off["error_message"], "")
        self.assertEqual(
            payload_off["txid_submit_url"],
            reverse("wallet:student_topup_submit_txid", kwargs={"order_id": order.id}),
        )

        # Enable ingestion + create FAILED payment with raw internal noise in raw_metadata
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        order.txid_attempt_count = 1
        order.save(update_fields=["txid_attempt_count"])
        failed_tx = "0x" + "1" * 64
        failed_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{failed_tx}:pending:1",
            txhash=failed_tx,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.FAILED,
            raw_metadata={
                "failure_reason": "reverted_on_chain",
                "error_message": "raw internal RPC stacktrace leak",
                "last_error": "http://secret-rpc-node:8545 timeout",
            },
        )
        payload_failed = build_topup_order_payload(order, self.tenant, tz)
        self.assertTrue(payload_failed["ingestion_enabled"])
        self.assertEqual(payload_failed["payment_id"], failed_payment.id)
        self.assertEqual(payload_failed["payment_status"], Payment.Status.FAILED)
        self.assertEqual(payload_failed["txhash"], failed_tx)
        self.assertEqual(payload_failed["attempts_remaining"], 4)
        self.assertEqual(
            payload_failed["poll_url"],
            reverse(
                "wallet:student_topup_payment_status",
                kwargs={"payment_id": failed_payment.id},
            ),
        )
        self.assertIn("reverted on-chain", payload_failed["error_message"].lower())
        self.assertNotIn("secret-rpc-node", payload_failed["error_message"])
        self.assertNotIn("stacktrace", payload_failed["error_message"])

        # Newer active PENDING_VERIFICATION payment supersedes prior FAILED payment
        active_tx = "0x" + "2" * 64
        active_payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student_user,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{active_tx}:pending:2",
            txhash=active_tx,
            gross_amount=Decimal("0.00"),
            net_amount=Decimal("0.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        payload_active = build_topup_order_payload(order, self.tenant, tz)
        self.assertEqual(payload_active["payment_id"], active_payment.id)
        self.assertEqual(
            payload_active["payment_status"], Payment.Status.PENDING_VERIFICATION
        )
        self.assertEqual(payload_active["txhash"], active_tx)
        self.assertEqual(payload_active["error_message"], "")

        # EXPIRED order exposes late-TXID submit URL
        order.status = Order.Status.EXPIRED
        order.save(update_fields=["status"])
        payload_expired = build_topup_order_payload(order, self.tenant, tz)
        self.assertEqual(
            payload_expired["txid_submit_url"],
            reverse(
                "wallet:student_topup_submit_late_txid", kwargs={"order_id": order.id}
            ),
        )


class LocalQrGeneratorTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def test_render_qr_svg_and_data_uri(self):
        from payments.qr import render_qr_data_uri, render_qr_svg

        svg = render_qr_svg(self.VALID_ADDRESS)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn('viewBox="0 0 ', svg)
        self.assertIn("<path", svg)

        data_uri = render_qr_data_uri(self.VALID_ADDRESS)
        self.assertTrue(data_uri.startswith("data:image/svg+xml;base64,"))
        decoded = base64.b64decode(data_uri.split(",", 1)[1]).decode("utf-8")
        self.assertEqual(decoded, svg)


class StudentTopUpHttpViewTests(RoleTestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.other_student = User.objects.create_user(
            username="other_topup_student",
            email="other_topup_student@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )

    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()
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

    def test_topup_endpoints_enforce_student_role_and_terms_gate(self):
        initiate_url = reverse("wallet:student_topup_initiate")
        self.assertEqual(initiate_url, "/wallet/topup/initiate/")

        anon_resp = self.anon_client.post(initiate_url, {"amount": "25.00"})
        self.assertEqual(anon_resp.status_code, 302)
        self.assertIn("/accounts/login/", anon_resp.url)

        teacher_resp = self.teacher_client.post(initiate_url, {"amount": "25.00"})
        self.assertEqual(teacher_resp.status_code, 403)

        TermsAcceptance.objects.filter(user=self.student_user).delete()
        unaccepted_resp = self.student_client.post(
            initiate_url,
            {"amount": "25.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(unaccepted_resp.status_code, 403)
        self.assertEqual(unaccepted_resp.json().get("error"), "terms_not_accepted")

    def test_topup_initiate_creates_order_and_reuses_unexpired_order(self):
        initiate_url = reverse("wallet:student_topup_initiate")

        resp1 = self.student_client.post(
            initiate_url,
            {"amount": "35.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp1.status_code, 200)
        data1 = resp1.json()
        self.assertTrue(data1["success"])
        self.assertFalse(data1["reused"])
        self.assertEqual(data1["amount"], "35.00")
        self.assertEqual(data1["currency"], "USD")
        self.assertEqual(data1["address"], self.VALID_ADDRESS)
        self.assertTrue(data1["qr_data_uri"].startswith("data:image/svg+xml;base64,"))

        order = Order.objects.get(pk=data1["order_id"])
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertGreater(order.expires_at, timezone.now())

        # Re-initiating within expiry window with different amount reuses existing order
        resp2 = self.student_client.post(
            initiate_url,
            {"amount": "60.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.json()
        self.assertTrue(data2["success"])
        self.assertTrue(data2["reused"])
        self.assertEqual(data2["order_id"], order.id)
        self.assertEqual(data2["amount"], "35.00")
        self.assertEqual(
            Order.objects.filter(tenant=self.tenant, student=self.student_user).count(),
            1,
        )

        # Even if min_topup_amount rises or active address is later retired, existing order still resumes
        self.tenant.min_topup_amount = Decimal("50.00")
        self.tenant.save(update_fields=["min_topup_amount"])
        self.active_address.status = PaymentAddress.Status.RETIRED
        self.active_address.save(update_fields=["status"])

        resp3 = self.student_client.post(
            initiate_url,
            {"amount": "35.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp3.status_code, 200)
        self.assertTrue(resp3.json()["reused"])
        self.assertEqual(resp3.json()["order_id"], order.id)
        self.assertEqual(resp3.json()["amount"], "35.00")

    def test_topup_initiate_validates_min_amount_and_inactive_address(self):
        initiate_url = reverse("wallet:student_topup_initiate")

        low_resp = self.student_client.post(
            initiate_url,
            {"amount": "19.99"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(low_resp.status_code, 400)
        low_data = low_resp.json()
        self.assertFalse(low_data["success"])
        self.assertIn("20.00", low_data["error"])
        self.assertEqual(Order.objects.count(), 0)

        self.active_address.status = PaymentAddress.Status.RETIRED
        self.active_address.save(update_fields=["status"])

        no_addr_resp = self.student_client.post(
            initiate_url,
            {"amount": "25.00"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(no_addr_resp.status_code, 400)
        self.assertIn("active payment address", no_addr_resp.json()["error"].lower())
        self.assertEqual(Order.objects.count(), 0)

    def test_topup_claim_updates_order_notifies_teacher_and_surfaces_in_review_queue(
        self,
    ):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("45.00"),
        )
        claim_url = reverse("wallet:student_topup_claim", kwargs={"order_id": order.id})
        self.assertEqual(claim_url, f"/wallet/topup/{order.id}/claim/")

        paid_at_local_str = (timezone.now() - timedelta(minutes=10)).strftime(
            "%Y-%m-%dT%H:%M"
        )
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.student_client.post(
                claim_url,
                {
                    "txhash": "0xclaimabc123",
                    "paid_at": paid_at_local_str,
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["success"])
        self.assertEqual(
            payload["message"],
            "Your payment claim has been submitted. The teacher will verify the deposit and credit your account shortly.",
        )

        order.refresh_from_db()
        self.assertIsNotNone(order.claimed_at)
        self.assertEqual(order.claimed_txhash, "0xclaimabc123")
        self.assertIsNotNone(order.claimed_paid_at)

        self.assertEqual(
            Notification.objects.filter(
                recipient=self.teacher_user,
                event_type=Notification.EventType.TOPUP_CLAIM_SUBMITTED,
            ).count(),
            1,
        )
        self.assertEqual(len(mail.outbox), 1)

        finance_resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(finance_resp.status_code, 200)
        self.assertContains(finance_resp, "0xclaimabc123")
        self.assertContains(finance_resp, 'data-amount="45.00"')
        self.assertContains(finance_resp, f'data-student-id="{self.student_user.id}"')

    def test_topup_claim_rejects_other_student_duplicate_and_expired_order(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        claim_url = reverse("wallet:student_topup_claim", kwargs={"order_id": order.id})

        TermsAcceptance.objects.create(
            user=self.other_student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )
        other_client = self.client_class()
        other_client.force_login(self.other_student)
        forbidden_resp = other_client.post(
            claim_url,
            {"txhash": "0xhijack"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(forbidden_resp.status_code, 403)

        first_resp = self.student_client.post(
            claim_url,
            {"txhash": "0xfirst"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(first_resp.status_code, 200)

        dup_resp = self.student_client.post(
            claim_url,
            {"txhash": "0xsecond"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(dup_resp.status_code, 409)

        expired_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="http-expired-claim",
            expires_at=timezone.now() - timedelta(minutes=5),
        )
        expired_resp = self.student_client.post(
            reverse(
                "wallet:student_topup_claim", kwargs={"order_id": expired_order.id}
            ),
            {"txhash": "0xexpired"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(expired_resp.status_code, 409)

    def test_wallet_page_and_navbar_trigger_render_modal_and_inactive_address_state(
        self,
    ):
        resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="navbarWalletTopupBtn"')
        self.assertContains(resp, 'href="/wallet/?topup=1"')
        self.assertContains(resp, 'id="topUpModal"')
        self.assertContains(resp, 'id="bep20AckCheckbox"')
        self.assertContains(resp, "topup-bep20-gate")
        self.assertContains(resp, 'id="topupDepositLockOverlay"')
        self.assertContains(resp, "topup-deposit-blurred")
        self.assertContains(
            resp,
            'id="showClaimFormBtn" disabled',
        )
        self.assertContains(
            resp,
            "I confirm I will send USDT on the BNB Smart Chain (BEP-20) network only.",
        )
        self.assertContains(resp, 'data-has-active-address="true"')
        # Address must NOT be exposed in rendered HTML before BEP-20 acknowledgment
        self.assertNotContains(resp, self.VALID_ADDRESS)
        self.assertNotContains(resp, 'id="topupInactiveAddressAlert"')

        # Retire active address -> modal disables order creation & shows informative alert
        self.active_address.status = PaymentAddress.Status.RETIRED
        self.active_address.save(update_fields=["status"])

        inactive_resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(inactive_resp.status_code, 200)
        self.assertContains(inactive_resp, 'data-has-active-address="false"')
        self.assertContains(inactive_resp, 'id="topupInactiveAddressAlert"')
        self.assertContains(inactive_resp, "Top-ups temporarily unavailable.")

    def test_topup_cancel_endpoint_cancels_unclaimed_order_and_enforces_guards(self):
        order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        cancel_url = reverse(
            "wallet:student_topup_cancel", kwargs={"order_id": order.id}
        )
        self.assertEqual(cancel_url, f"/wallet/topup/{order.id}/cancel/")

        # Other student gets 403
        TermsAcceptance.objects.create(
            user=self.other_student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )
        other_client = self.client_class()
        other_client.force_login(self.other_student)
        self.assertEqual(
            other_client.post(
                cancel_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
            ).status_code,
            403,
        )

        # Unaccepted terms gets 403 terms_not_accepted
        TermsAcceptance.objects.filter(user=self.student_user).delete()
        terms_resp = self.student_client.post(
            cancel_url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(terms_resp.status_code, 403)
        self.assertEqual(terms_resp.json().get("error"), "terms_not_accepted")

        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

        # Owner cancels unclaimed pending order -> 200 CANCELLED
        ok_resp = self.student_client.post(
            cancel_url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.json()["success"])
        self.assertEqual(ok_resp.json()["status"], Order.Status.CANCELLED)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

        # Re-cancelling cancelled order -> 409
        self.assertEqual(
            self.student_client.post(
                cancel_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
            ).status_code,
            409,
        )

        # Cancelling an already-claimed order -> 409
        claimed_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("40.00"),
        )
        with self.captureOnCommitCallbacks(execute=True):
            submit_topup_claim(
                tenant=self.tenant,
                student=self.student_user,
                order=claimed_order,
                txhash="0xclaimed",
            )
        claimed_cancel_resp = self.student_client.post(
            reverse(
                "wallet:student_topup_cancel", kwargs={"order_id": claimed_order.id}
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(claimed_cancel_resp.status_code, 409)

    def test_order_instructions_endpoint_is_owner_scoped_and_supports_all_order_purposes(
        self,
    ):
        wallet_order = create_topup_order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("25.00"),
        )
        instructions_url = reverse(
            "wallet:student_order_instructions", kwargs={"order_id": wallet_order.id}
        )
        self.assertEqual(
            instructions_url, f"/wallet/orders/{wallet_order.id}/instructions/"
        )

        # Other student gets 403
        TermsAcceptance.objects.create(
            user=self.other_student,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )
        other_client = self.client_class()
        other_client.force_login(self.other_student)
        self.assertEqual(
            other_client.get(
                instructions_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
            ).status_code,
            403,
        )

        # Unaccepted terms gets 403 terms_not_accepted
        TermsAcceptance.objects.filter(user=self.student_user).delete()
        terms_resp = self.student_client.get(
            instructions_url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(terms_resp.status_code, 403)
        self.assertEqual(terms_resp.json().get("error"), "terms_not_accepted")

        TermsAcceptance.objects.create(
            user=self.student_user,
            tenant=self.tenant,
            version=settings.TERMS_CURRENT_VERSION,
            ip_address="127.0.0.1",
        )

        # Owner gets 200 with address and QR for WALLET_TOPUP
        ok_resp = self.student_client.get(
            instructions_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        self.assertEqual(ok_resp.status_code, 200)
        ok_data = ok_resp.json()
        self.assertTrue(ok_data["success"])
        self.assertEqual(ok_data["order_id"], wallet_order.id)
        self.assertEqual(ok_data["address"], self.VALID_ADDRESS)
        self.assertTrue(ok_data["qr_data_uri"].startswith("data:image/"))

        # Cancel wallet_order, then test < $20 SINGLE_LESSON_TOPUP and PACKAGE_CHECKOUT
        wallet_order.status = Order.Status.CANCELLED
        wallet_order.save(update_fields=["status"])

        single_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("5.00"),
            currency="USD",
            order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
            target_lesson_option="regular_25",
            idempotency_key="test-instr-single-1",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        single_resp = self.student_client.get(
            reverse(
                "wallet:student_order_instructions",
                kwargs={"order_id": single_order.id},
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(single_resp.status_code, 200)
        self.assertEqual(single_resp.json()["address"], self.VALID_ADDRESS)
        self.assertEqual(
            single_resp.json()["order_purpose"], Order.Purpose.SINGLE_LESSON_TOPUP
        )

        single_order.status = Order.Status.CANCELLED
        single_order.save(update_fields=["status"])

        pkg_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("12.00"),
            currency="USD",
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            idempotency_key="test-instr-pkg-1",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        pkg_resp = self.student_client.get(
            reverse(
                "wallet:student_order_instructions",
                kwargs={"order_id": pkg_order.id},
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(pkg_resp.status_code, 200)
        self.assertEqual(pkg_resp.json()["address"], self.VALID_ADDRESS)
        self.assertEqual(
            pkg_resp.json()["order_purpose"], Order.Purpose.PACKAGE_CHECKOUT
        )

        # Cancelled / expired order returns 409
        pkg_order.status = Order.Status.EXPIRED
        pkg_order.save(update_fields=["status"])
        expired_resp = self.student_client.get(
            reverse(
                "wallet:student_order_instructions",
                kwargs={"order_id": pkg_order.id},
            ),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(expired_resp.status_code, 409)
