import re
from datetime import time, timedelta
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking, RegularAvailability
from notifications.models import Notification
from payments.models import Order, PaymentAddress, Payout
from wallet.models import Wallet


class Pr5bFullCycleRehearsalE2ETests(TestCase):
    TEACHER_BEP20_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    STUDENT_REFUND_ADDRESS = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="mary_rehearsal",
            email="mary.rehearsal@example.com",
            password="TeacherPassword123!",
            role=User.Role.TEACHER,
            first_name="Mary",
            last_name="Tutor",
            is_email_verified=True,
            timezone="UTC",
        )
        self.teacher_profile = self.teacher_user.teacher_profile
        self.teacher_profile.lesson_price = Decimal("20.00")
        self.teacher_profile.lesson_price_25 = Decimal("10.00")
        self.teacher_profile.offers_trial = False
        self.teacher_profile.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher_profile)
        # Rehearsal booking-hold step requires payments_enabled=True (staging / controlled window).
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.student_user = User.objects.create_user(
            username="student_rehearsal",
            email="student.rehearsal@example.com",
            password="StudentPassword123!",
            role=User.Role.STUDENT,
            first_name="Alice",
            last_name="Smoke",
            is_email_verified=True,
            timezone="UTC",
        )

        self.tz = ZoneInfo("UTC")
        self.future_day = timezone.localdate() + timedelta(days=2)
        RegularAvailability.objects.create(
            teacher=self.teacher_profile,
            day_of_week=self.future_day.weekday(),
            start_time=time(9, 0),
            end_time=time(17, 0),
        )
        self.slot_start = timezone.datetime.combine(
            self.future_day, time(10, 0), tzinfo=self.tz
        )

        self.student_client = Client()
        self.assertTrue(
            self.student_client.login(
                username="student_rehearsal", password="StudentPassword123!"
            )
        )
        self.teacher_client = Client()
        self.assertTrue(
            self.teacher_client.login(
                username="mary_rehearsal", password="TeacherPassword123!"
            )
        )

    def test_pr5b_full_cycle_rehearsal_end_to_end(self):
        # ------------------------------------------------------------------
        # Step 0: Initial Teacher Address Provisioning (First Address Rule)
        # ------------------------------------------------------------------
        addr_out = StringIO()
        call_command(
            "set_tenant_address",
            tenant_id=self.tenant.id,
            address=self.TEACHER_BEP20_ADDRESS,
            stdout=addr_out,
        )
        active_addr = PaymentAddress.objects.get(tenant=self.tenant)
        self.assertEqual(active_addr.status, PaymentAddress.Status.ACTIVE)
        self.assertEqual(active_addr.address, self.TEACHER_BEP20_ADDRESS)
        self.assertIsNotNone(active_addr.activates_at)

        # ------------------------------------------------------------------
        # Step 1: Deposit ($20.00), "I Have Paid" Claim & Manual Crediting
        # ------------------------------------------------------------------
        # Accept Terms gate first
        terms_resp = self.student_client.post(
            reverse("accounts:accept_terms"),
            {"accepted": "true", "version": settings.TERMS_CURRENT_VERSION},
        )
        self.assertEqual(terms_resp.status_code, 200)

        # Student wallet page renders mandatory BEP-20 acknowledgment checkbox
        pre_topup_page = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(pre_topup_page.status_code, 200)
        self.assertContains(pre_topup_page, 'id="bep20AckCheckbox"')

        # Initiate $20.00 top-up order
        init_resp = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {"amount": "20.00"},
        )
        self.assertEqual(init_resp.status_code, 200)
        init_data = init_resp.json()
        self.assertTrue(init_data["success"])
        self.assertEqual(init_data["amount"], "20.00")
        self.assertEqual(init_data["address"], self.TEACHER_BEP20_ADDRESS)
        order_id = init_data["order_id"]

        # Student submits "I Have Paid" claim with test txhash
        claim_tx_1 = "0xrehearsal_topup_tx_001"
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            claim_resp = self.student_client.post(
                reverse("wallet:student_topup_claim", kwargs={"order_id": order_id}),
                {"txhash": claim_tx_1},
            )
        self.assertEqual(claim_resp.status_code, 200)
        self.assertTrue(claim_resp.json()["success"])

        order_1 = Order.objects.get(pk=order_id)
        self.assertIsNotNone(order_1.claimed_at)
        self.assertEqual(order_1.claimed_txhash, claim_tx_1)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.teacher_user,
                event_type=Notification.EventType.TOPUP_CLAIM_SUBMITTED,
            ).exists()
        )
        self.assertTrue(
            any(
                self.teacher_user.email in msg.to and claim_tx_1 in msg.body
                for msg in mail.outbox
            )
        )

        # Teacher views Finance Review Queue and sees pre-fillable Credit Deposit button
        finance_resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(finance_resp.status_code, 200)
        self.assertContains(finance_resp, "btn-credit-deposit")
        self.assertContains(finance_resp, f'data-student-id="{self.student_user.id}"')
        self.assertContains(finance_resp, 'data-amount="20.00"')
        self.assertContains(finance_resp, f'data-reference="{claim_tx_1}"')

        # Teacher credits the $20.00 manual deposit
        with self.captureOnCommitCallbacks(execute=True):
            credit_resp = self.teacher_client.post(
                reverse("payments:manual_topup"),
                {
                    "student": self.student_user.id,
                    "amount": "20.00",
                    "reference_id": claim_tx_1,
                    "notes": "PR 5B Step 1 rehearsal credit",
                    "idempotency_key": "pr5b-step1-credit-idem",
                },
            )
        self.assertEqual(credit_resp.status_code, 200)
        self.assertTrue(credit_resp.json()["success"])

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student_user)
        self.assertEqual(wallet.settled_balance, Decimal("20.00"))
        self.assertEqual(wallet.reserved_balance, Decimal("0.00"))
        self.assertEqual(wallet.available_balance, Decimal("20.00"))

        # Navbar balance badge reflects $20.00 available
        wallet_page_resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(wallet_page_resp.status_code, 200)
        self.assertContains(
            wallet_page_resp, '<span id="navbarWalletAmount">$20.00</span>'
        )

        # ------------------------------------------------------------------
        # Step 2: Lesson Booking Hold ($20.00) & Completion Settlement
        # ------------------------------------------------------------------
        with self.captureOnCommitCallbacks(execute=True):
            book_resp = self.student_client.post(
                reverse("booking:book_slot"),
                {
                    "start_at": self.slot_start.isoformat(),
                    "lesson_option": "regular_50",
                },
            )
        self.assertEqual(book_resp.status_code, 200)
        booking_id = book_resp.json()["booking_id"]

        booking = Booking.objects.get(pk=booking_id)
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.RESERVED)
        self.assertEqual(booking.held_amount, Decimal("20.00"))

        wallet.refresh_from_db()
        self.assertEqual(wallet.available_balance, Decimal("0.00"))
        self.assertEqual(wallet.reserved_balance, Decimal("20.00"))
        self.assertEqual(wallet.settled_balance, Decimal("20.00"))

        # Teacher accepts the booking -> CONFIRMED
        with self.captureOnCommitCallbacks(execute=True):
            accept_resp = self.teacher_client.post(
                reverse(
                    "booking:respond_to_booking", kwargs={"booking_id": booking.id}
                ),
                {"action": "accept"},
            )
        self.assertEqual(accept_resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

        # Simulate lesson end passing so teacher can mark COMPLETED
        past_end = timezone.now() - timedelta(minutes=10)
        Booking.objects.filter(pk=booking.pk).update(
            start_at=past_end - timedelta(minutes=50),
            end_at=past_end,
        )

        with self.captureOnCommitCallbacks(execute=True):
            complete_resp = self.teacher_client.post(
                reverse("booking:complete_lesson", kwargs={"booking_id": booking.id}),
                {"note": "PR 5B rehearsal lesson completed"},
            )
        self.assertEqual(complete_resp.status_code, 200)

        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.COMPLETED)
        self.assertEqual(booking.payment_status, Booking.PaymentStatus.CONSUMED)
        self.assertEqual(booking.settlement_reason, Booking.SettlementReason.COMPLETED)

        wallet.refresh_from_db()
        self.assertEqual(wallet.reserved_balance, Decimal("0.00"))
        self.assertEqual(wallet.settled_balance, Decimal("0.00"))
        self.assertEqual(wallet.available_balance, Decimal("0.00"))

        # Dispute eligibility is closed once COMPLETED
        dispute_resp = self.student_client.post(
            reverse("booking:open_dispute", kwargs={"booking_id": booking.id}),
            {"reason": "Post-completion check"},
        )
        self.assertNotEqual(dispute_resp.status_code, 200)

        # ------------------------------------------------------------------
        # Step 3: Refund Cycle ($20.00 top-up -> 2-stage refund -> $0.00)
        # Uses $20.00 (default tenant.min_topup_amount) so config stays untouched.
        # ------------------------------------------------------------------
        init_2_resp = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {"amount": "20.00"},
        )
        self.assertEqual(init_2_resp.status_code, 200)
        order_2_id = init_2_resp.json()["order_id"]

        claim_tx_2 = "0xrehearsal_topup_tx_002"
        with self.captureOnCommitCallbacks(execute=True):
            claim_2_resp = self.student_client.post(
                reverse("wallet:student_topup_claim", kwargs={"order_id": order_2_id}),
                {"txhash": claim_tx_2},
            )
        self.assertEqual(claim_2_resp.status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            credit_2_resp = self.teacher_client.post(
                reverse("payments:manual_topup"),
                {
                    "student": self.student_user.id,
                    "amount": "20.00",
                    "reference_id": claim_tx_2,
                    "notes": "PR 5B Step 3 refund rehearsal credit",
                    "idempotency_key": "pr5b-step3-credit-idem",
                },
            )
        self.assertEqual(credit_2_resp.status_code, 200)

        # Student initiates two-stage refund request for $20.00
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            payout_req_resp = self.student_client.post(
                reverse("wallet:student_payout_request"),
                {
                    "amount": "20.00",
                    "destination": self.STUDENT_REFUND_ADDRESS,
                    "notes": "PR 5B Step 3 refund test",
                },
            )
        self.assertEqual(payout_req_resp.status_code, 200)
        payout_data = payout_req_resp.json()
        self.assertTrue(payout_data["success"])
        payout_id = payout_data["payout_id"]
        self.assertEqual(payout_data["status"], Payout.Status.PENDING_CONFIRMATION)

        # Extract 24h email verification path from the student confirmation email
        self.assertGreaterEqual(len(mail.outbox), 1)
        confirm_match = re.search(
            r"/wallet/payouts/confirm/[A-Za-z0-9_-]+/",
            mail.outbox[-1].body,
        )
        self.assertIsNotNone(confirm_match, "Confirmation URL missing from email body")
        confirm_path = confirm_match.group(0)

        # Stage 2 GET preview then POST confirmation -> REQUESTED + PAYOUT_HOLD
        confirm_get = self.student_client.get(confirm_path)
        self.assertEqual(confirm_get.status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            confirm_post = self.student_client.post(confirm_path)
        self.assertEqual(confirm_post.status_code, 200)

        payout = Payout.objects.get(pk=payout_id)
        self.assertEqual(payout.status, Payout.Status.REQUESTED)
        wallet.refresh_from_db()
        self.assertEqual(wallet.available_balance, Decimal("0.00"))
        self.assertEqual(wallet.reserved_balance, Decimal("20.00"))

        # Teacher marks PROCESSING then COMPLETES payout with mock txhash
        with self.captureOnCommitCallbacks(execute=True):
            proc_resp = self.teacher_client.post(
                reverse(
                    "payments:payout_mark_processing",
                    kwargs={"payout_id": payout.id},
                )
            )
        self.assertEqual(proc_resp.status_code, 200)

        refund_txhash = "0xrehearsal_payout_tx_003"
        with self.captureOnCommitCallbacks(execute=True):
            comp_payout_resp = self.teacher_client.post(
                reverse(
                    "payments:payout_complete",
                    kwargs={"payout_id": payout.id},
                ),
                {"txhash": refund_txhash},
            )
        self.assertEqual(comp_payout_resp.status_code, 200)

        payout.refresh_from_db()
        self.assertEqual(payout.status, Payout.Status.COMPLETED)
        self.assertEqual(payout.external_ref, refund_txhash)

        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("0.00"))
        self.assertEqual(wallet.reserved_balance, Decimal("0.00"))
        self.assertEqual(wallet.available_balance, Decimal("0.00"))

        # ------------------------------------------------------------------
        # Step 4: Mathematical Audit & Read-Only Verification Helper
        # ------------------------------------------------------------------
        reconcile_out = StringIO()
        call_command(
            "reconcile_wallet_balances",
            tenant_id=self.tenant.id,
            stdout=reconcile_out,
        )
        self.assertIn("PASSED", reconcile_out.getvalue())

        verify_out = StringIO()
        call_command(
            "verify_pr5b_rehearsal",
            tenant_id=self.tenant.id,
            student_email=self.student_user.email,
            stdout=verify_out,
        )
        self.assertIn("PASSED", verify_out.getvalue())
