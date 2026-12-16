import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Tenant, TermsAcceptance, User
from booking.models import Booking
from notifications.models import Notification
from packages.models import PackageOffer, StudentPackage
from payments.models import Order, Payment, PaymentAddress, TenantPaymentAccount
from wallet.exceptions import InsufficientBalanceError, WalletFrozenError
from wallet.models import LedgerEntry, Wallet
from wallet.services import (
    credit_wallet,
    get_or_create_wallet,
    reconcile_wallet_balances,
    reserve_funds,
)


class OrderPurposeAndCleanTests(TestCase):
    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_order_purpose",
            email="teacher_order_purpose@example.com",
            password="password123",
            role=User.Role.TEACHER,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.student_user = User.objects.create_user(
            username="student_order_purpose",
            email="student_order_purpose@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        self.offer = PackageOffer.objects.filter(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        ).first()

    def test_package_checkout_order_bypasses_min_topup_down_to_dust_threshold(self):
        order = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("1.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            locked_checkout_snapshot={"total_price": "95.00"},
            idempotency_key="pkg-order-dust-1",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        order.full_clean()
        order.save()

        below_dust = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("0.99"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            idempotency_key="pkg-order-dust-099",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ValidationError):
            below_dust.full_clean()

    def test_package_checkout_order_requires_target_offer_and_protect_on_delete(self):
        missing_offer = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("10.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=None,
            idempotency_key="pkg-order-no-offer",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ValidationError):
            missing_offer.full_clean()

        valid_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("10.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            idempotency_key="pkg-order-protect",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        self.assertEqual(valid_order.target_offer_id, self.offer.id)
        with self.assertRaises(ProtectedError):
            self.offer.delete()

    def test_single_lesson_topup_requires_valid_lesson_option_and_enforces_dust_floor(
        self,
    ):
        for option in ("trial", "regular_25", "regular_50"):
            order = Order(
                tenant=self.tenant,
                student=self.student_user,
                amount=Decimal("5.00"),
                currency="USD",
                status=Order.Status.PENDING,
                order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
                target_lesson_option=option,
                idempotency_key=f"single-order-{option}",
                expires_at=timezone.now() + timedelta(hours=24),
            )
            order.full_clean()

        missing_option = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("5.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
            target_lesson_option="",
            idempotency_key="single-order-empty",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ValidationError):
            missing_option.full_clean()

        invalid_option = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("5.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
            target_lesson_option="vip_90",
            idempotency_key="single-order-invalid",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        with self.assertRaises(ValidationError):
            invalid_option.full_clean()

    def test_wallet_topup_default_still_enforces_tenant_min_topup_amount(self):
        order = Order(
            tenant=self.tenant,
            student=self.student_user,
            amount=Decimal("19.99"),
            currency="USD",
            status=Order.Status.PENDING,
            idempotency_key="wallet-order-below-min",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        self.assertEqual(order.order_purpose, Order.Purpose.WALLET_TOPUP)
        with self.assertRaises(ValidationError):
            order.full_clean()


class CheckoutInitiationAndGuardsTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_checkout_guard",
            email="teacher_checkout_guard@example.com",
            password="password123",
            role=User.Role.TEACHER,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save()

        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.active_address = PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

        self.student = User.objects.create_user(
            username="student_checkout_guard",
            email="student_checkout_guard@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        self.other_student = User.objects.create_user(
            username="other_student_checkout_guard",
            email="other_student_checkout_guard@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        TermsAcceptance.objects.create(
            user=self.student,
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
        self.student_client = self.client_class()
        self.student_client.force_login(self.student)
        self.other_client = self.client_class()
        self.other_client.force_login(self.other_student)

        self.public_offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )  # 5 * (20 * 0.95) = 5 * 19.00 = 95.00
        self.private_offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="VIP Private Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("30.00"),
            visibility=PackageOffer.Visibility.PRIVATE,
            validity_days=60,
        )
        self.private_offer.eligible_students.add(self.student)

    def test_package_checkout_captures_snapshot_and_floors_sub_dollar_shortfall(self):
        from packages.services import initiate_package_checkout

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("94.50"),
            idempotency_key="seed-subdollar-9450",
            reference_id="seed-9450",
            description="Seed wallet",
        )
        # 95.00 - 94.50 = 0.50 shortfall -> floored to $1.00 DUST_THRESHOLD
        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.public_offer.id,
        )
        self.assertEqual(order.order_purpose, Order.Purpose.PACKAGE_CHECKOUT)
        self.assertEqual(order.target_offer_id, self.public_offer.id)
        self.assertEqual(order.amount, Decimal("1.00"))
        self.assertEqual(order.locked_checkout_snapshot["total_price"], "95.00")
        self.assertEqual(
            order.locked_checkout_snapshot["prior_available_balance"], "94.50"
        )
        self.assertEqual(order.locked_checkout_snapshot["expected_shortfall"], "0.50")
        self.assertEqual(order.locked_checkout_snapshot["lesson_count"], 5)
        self.assertEqual(order.locked_checkout_snapshot["duration_minutes"], 50)
        self.assertEqual(order.locked_checkout_snapshot["regular_unit_price"], "20.00")

    def test_zero_or_negative_shortfall_rejected_with_400_on_checkout_initiate(self):
        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("95.00"),
            idempotency_key="seed-full-9500",
            reference_id="seed-9500",
            description="Seed full balance",
        )
        resp_pkg = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.public_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_pkg.status_code, 400)
        self.assertFalse(resp_pkg.json()["success"])

        resp_single = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                "target_lesson_option": "regular_50",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_single.status_code, 400)
        self.assertFalse(resp_single.json()["success"])
        self.assertEqual(Order.objects.count(), 0)

    def test_stale_unclaimed_order_is_auto_cancelled_on_replacement_checkout(self):
        from payments.services import create_topup_order

        stale = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        resp = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.public_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertFalse(data["reused"])
        self.assertEqual(data["order_purpose"], Order.Purpose.PACKAGE_CHECKOUT)
        self.assertEqual(data["amount"], "95.00")

        stale.refresh_from_db()
        self.assertEqual(stale.status, Order.Status.CANCELLED)

        new_order = Order.objects.get(pk=data["order_id"])
        self.assertNotEqual(new_order.pk, stale.pk)
        self.assertEqual(new_order.status, Order.Status.PENDING)

    def test_active_claim_or_crypto_payment_returns_409_conflict_on_replacement(self):
        from payments.services import create_topup_order, submit_topup_claim

        claimed_order = create_topup_order(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("25.00"),
        )
        submit_topup_claim(
            tenant=self.tenant,
            student=self.student,
            order=claimed_order,
            txhash="0xmanualclaim99",
        )

        resp_claimed = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.public_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_claimed.status_code, 409)
        claimed_order.refresh_from_db()
        self.assertEqual(claimed_order.status, Order.Status.PENDING)

        # Clean claimed order, test active crypto Payment (PENDING_VERIFICATION & NEEDS_REVIEW)
        claimed_order.status = Order.Status.CANCELLED
        claimed_order.save(update_fields=["status"])

        for payment_status in (
            Payment.Status.PENDING_VERIFICATION,
            Payment.Status.NEEDS_REVIEW,
        ):
            active_order = create_topup_order(
                tenant=self.tenant,
                student=self.student,
                amount=Decimal("30.00"),
            )
            txhash = f"0x{payment_status.lower().encode().hex():0<64}"[:66]
            Payment.objects.create(
                tenant=self.tenant,
                order=active_order,
                claimed_by=self.student,
                provider="crypto_usdt",
                external_id=f"bsc_usdt:{txhash}:pending:{active_order.id}",
                txhash=txhash,
                gross_amount=Decimal("30.00"),
                net_amount=Decimal("30.00"),
                currency="USD",
                status=payment_status,
            )
            resp = self.student_client.post(
                reverse("wallet:student_topup_initiate"),
                {
                    "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                    "target_lesson_option": "regular_50",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            self.assertEqual(resp.status_code, 409)
            active_order.refresh_from_db()
            self.assertEqual(active_order.status, Order.Status.PENDING)

            active_order.status = Order.Status.CANCELLED
            active_order.save(update_fields=["status"])

    def test_private_or_inactive_offer_returns_404_for_unauthorized_student(self):
        # Other student is not in private_offer.eligible_students -> 404
        resp_unauth = self.other_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.private_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_unauth.status_code, 404)

        # Eligible student succeeds
        resp_auth = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.private_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_auth.status_code, 200)
        self.assertEqual(resp_auth.json()["amount"], "30.00")

        # Inactive offer returns 404 even for eligible student
        self.private_offer.is_active = False
        self.private_offer.save(update_fields=["is_active"])
        resp_inactive = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.PACKAGE_CHECKOUT,
                "target_offer_id": str(self.private_offer.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_inactive.status_code, 404)

    def test_single_lesson_trial_checkout_rejects_ineligible_students(self):
        # Eligible student succeeds for $5.00 trial (< $20 min_topup_amount)
        resp_ok = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                "target_lesson_option": "trial",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_ok.status_code, 200)
        self.assertEqual(resp_ok.json()["amount"], "5.00")
        self.assertEqual(
            resp_ok.json()["order_purpose"], Order.Purpose.SINGLE_LESSON_TOPUP
        )

        # Student with prior booking is ineligible -> 400
        now = timezone.now()
        Booking.objects.create(
            student=self.other_student,
            teacher=self.teacher,
            start_at=now + timedelta(days=2),
            end_at=now + timedelta(days=2, minutes=25),
            status=Booking.Status.CONFIRMED,
            lesson_type=Booking.LessonType.TRIAL,
            price=Decimal("5.00"),
            held_amount=Decimal("5.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
        )
        resp_ineligible = self.other_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                "target_lesson_option": "trial",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_ineligible.status_code, 400)

        # Teacher disabling offers_trial or trial_price == 0 -> 400
        self.teacher.offers_trial = False
        self.teacher.save(update_fields=["offers_trial"])
        resp_no_trial = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                "target_lesson_option": "trial",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_no_trial.status_code, 400)

        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("0.00")
        self.teacher.save(update_fields=["offers_trial", "trial_price"])
        resp_free_trial = self.student_client.post(
            reverse("wallet:student_topup_initiate"),
            {
                "order_purpose": Order.Purpose.SINGLE_LESSON_TOPUP,
                "target_lesson_option": "trial",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp_free_trial.status_code, 400)


class CryptoReviewGatingPackageTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_crypto_gate",
            email="teacher_crypto_gate@example.com",
            password="password123",
            role=User.Role.TEACHER,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.min_topup_amount = Decimal("20.00")
        self.tenant.save(update_fields=["payments_enabled", "min_topup_amount"])

        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        from payments.models import TenantPaymentAccount

        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        self.student = User.objects.create_user(
            username="student_crypto_gate",
            email="student_crypto_gate@example.com",
            password="password123",
            role=User.Role.STUDENT,
        )
        self.offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )

    def _seed_prior_crypto_completion(self):
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'8' * 64}:0",
            txhash="0x" + "8" * 64,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )

    def test_evaluate_review_reason_bypasses_min_topup_only_for_checkouts(self):
        from payments.providers.crypto_usdt.services import (
            ReviewReason,
            _evaluate_matched_usdt_review_reason,
        )

        self._seed_prior_crypto_completion()
        now = timezone.now()

        pkg_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("1.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            locked_checkout_snapshot={"total_price": "95.00"},
            idempotency_key="gate-pkg-1",
            expires_at=now + timedelta(hours=24),
        )
        single_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("5.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.SINGLE_LESSON_TOPUP,
            target_lesson_option="trial",
            idempotency_key="gate-single-5",
            expires_at=now + timedelta(hours=24),
        )
        wallet_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("15.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.WALLET_TOPUP,
            idempotency_key="gate-wallet-15",
            expires_at=now + timedelta(hours=24),
        )
        high_pkg_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("150.01"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            idempotency_key="gate-pkg-high",
            expires_at=now + timedelta(hours=24),
        )

        with self.settings(AUTO_CREDIT_ENABLED=True):
            self.assertIsNone(
                _evaluate_matched_usdt_review_reason(
                    tenant=self.tenant,
                    student=self.student,
                    order=pkg_order,
                    amount_usd=Decimal("1.00"),
                    block_time=pkg_order.created_at + timedelta(minutes=1),
                    to_address=self.VALID_ADDRESS,
                )
            )
            self.assertIsNone(
                _evaluate_matched_usdt_review_reason(
                    tenant=self.tenant,
                    student=self.student,
                    order=single_order,
                    amount_usd=Decimal("5.00"),
                    block_time=single_order.created_at + timedelta(minutes=1),
                    to_address=self.VALID_ADDRESS,
                )
            )
            self.assertEqual(
                _evaluate_matched_usdt_review_reason(
                    tenant=self.tenant,
                    student=self.student,
                    order=wallet_order,
                    amount_usd=Decimal("15.00"),
                    block_time=wallet_order.created_at + timedelta(minutes=1),
                    to_address=self.VALID_ADDRESS,
                ),
                ReviewReason.BELOW_MINIMUM,
            )
            self.assertEqual(
                _evaluate_matched_usdt_review_reason(
                    tenant=self.tenant,
                    student=self.student,
                    order=high_pkg_order,
                    amount_usd=Decimal("150.01"),
                    block_time=high_pkg_order.created_at + timedelta(minutes=1),
                    to_address=self.VALID_ADDRESS,
                ),
                ReviewReason.ABOVE_CEILING,
            )

    def test_first_deposit_still_routes_package_checkout_to_needs_review(self):
        from payments.providers.crypto_usdt.services import (
            ReviewReason,
            _evaluate_matched_usdt_review_reason,
        )

        now = timezone.now()
        pkg_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("5.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.offer,
            idempotency_key="gate-pkg-first",
            expires_at=now + timedelta(hours=24),
        )
        with self.settings(AUTO_CREDIT_ENABLED=True):
            self.assertEqual(
                _evaluate_matched_usdt_review_reason(
                    tenant=self.tenant,
                    student=self.student,
                    order=pkg_order,
                    amount_usd=Decimal("5.00"),
                    block_time=pkg_order.created_at + timedelta(minutes=1),
                    to_address=self.VALID_ADDRESS,
                ),
                ReviewReason.FIRST_DEPOSIT,
            )


class WalletPurchaseAndAutoFulfillTests(TestCase):
    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_auto_fulfill",
            email="teacher_auto_fulfill@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.lesson_price_25 = Decimal("12.00")
        self.teacher.save()
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )

        self.student = User.objects.create_user(
            username="student_auto_fulfill",
            email="student_auto_fulfill@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.other_student = User.objects.create_user(
            username="other_student_auto_fulfill",
            email="other_student_auto_fulfill@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )  # 5 * 19.00 = 95.00

    def test_terms_current_version_is_2026_2(self):
        self.assertEqual(settings.TERMS_CURRENT_VERSION, "2026.2")

    def test_purchase_package_from_wallet_locks_funds_mints_package_and_reconciles(
        self,
    ):
        from packages.services import purchase_package_from_wallet

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("100.00"),
            idempotency_key="seed-wallet-buy-100",
            reference_id="seed-100",
            description="Seed funds",
        )

        ws_events = []
        with patch(
            "notifications.services._broadcast_user_group_event",
            side_effect=lambda payload, user_id, label: ws_events.append(
                (user_id, payload)
            ),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                pkg = purchase_package_from_wallet(
                    tenant=self.tenant,
                    student=self.student,
                    offer_id=self.offer.id,
                )

        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("100.00"))
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("5.00"))

        self.assertEqual(pkg.total_credits, 5)
        self.assertEqual(pkg.total_paid, Decimal("95.00"))
        self.assertEqual(pkg.regular_unit_price_snapshot, Decimal("20.00"))
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)
        self.assertIsNone(pkg.source_order)

        lock_entry = LedgerEntry.objects.get(
            idempotency_key=f"tenant:{self.tenant.id}:package:{pkg.id}:lock"
        )
        self.assertEqual(lock_entry.entry_type, LedgerEntry.EntryType.PACKAGE_LOCK)
        self.assertEqual(lock_entry.amount, Decimal("95.00"))
        self.assertEqual(lock_entry.package_after, Decimal("95.00"))

        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

        balance_frames = [
            p for _, p in ws_events if p.get("type") == "wallet_balance_updated"
        ]
        self.assertEqual(len(balance_frames), 1)
        self.assertEqual(balance_frames[0]["available_balance"], "5.00")
        self.assertEqual(balance_frames[0]["package_balance"], "95.00")

    def test_purchase_package_from_wallet_rejects_frozen_insufficient_and_private(self):
        from packages.exceptions import PackageOfferNotFoundError
        from packages.services import purchase_package_from_wallet

        private_offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Private Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("30.00"),
            visibility=PackageOffer.Visibility.PRIVATE,
        )
        private_offer.eligible_students.add(self.student)

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.other_student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("200.00"),
            idempotency_key="seed-other-200",
            reference_id="seed-other-200",
            description="Seed",
        )
        with self.assertRaises(PackageOfferNotFoundError):
            purchase_package_from_wallet(
                tenant=self.tenant,
                student=self.other_student,
                offer_id=private_offer.id,
            )

        student_wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=student_wallet,
            amount=Decimal("20.00"),
            idempotency_key="seed-low-20",
            reference_id="seed-low-20",
            description="Seed",
        )
        with self.assertRaises(InsufficientBalanceError):
            purchase_package_from_wallet(
                tenant=self.tenant,
                student=self.student,
                offer_id=private_offer.id,
            )

        student_wallet.is_frozen = True
        student_wallet.save(update_fields=["is_frozen"])
        with self.assertRaises(WalletFrozenError):
            purchase_package_from_wallet(
                tenant=self.tenant,
                student=self.student,
                offer_id=private_offer.id,
            )

    def test_auto_fulfill_mints_from_locked_snapshot_and_emits_unified_ws_notif_email(
        self,
    ):
        from packages.services import initiate_package_checkout
        from payments.services import mark_payment_successful

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("40.00"),
            idempotency_key="seed-hybrid-40",
            reference_id="seed-40",
            description="Prior balance",
        )
        # 95.00 - 40.00 = 55.00 shortfall
        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.offer.id,
        )
        self.assertEqual(order.amount, Decimal("55.00"))

        # Teacher edits offer discount and title mid-review BEFORE crypto settlement
        self.offer.title = "Edited Mid-Review Title"
        self.offer.discount_percent = Decimal("0.00")
        self.offer.is_active = False
        self.offer.save()
        self.teacher.lesson_price = Decimal("30.00")
        self.teacher.save()

        txhash = "0x" + "a1" * 32
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("55.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("55.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )

        ws_events = []
        with patch(
            "notifications.services._broadcast_user_group_event",
            side_effect=lambda payload, user_id, label: ws_events.append(
                (user_id, payload)
            ),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                mark_payment_successful(payment=payment)

        # Package minted strictly from snapshot ($95.00, 5 credits, original title & $20 regular rate)
        pkg = StudentPackage.objects.get(source_order=order)
        self.assertEqual(pkg.title, "5-Lesson Pack (50 min)")
        self.assertEqual(pkg.total_paid, Decimal("95.00"))
        self.assertEqual(pkg.regular_unit_price_snapshot, Decimal("20.00"))
        self.assertEqual(pkg.total_credits, 5)
        self.assertEqual(pkg.status, StudentPackage.Status.ACTIVE)

        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("95.00"))
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("0.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

        # Exactly ONE final wallet_balance_updated WS frame (no $95 available_balance flicker!)
        balance_frames = [
            p for _, p in ws_events if p.get("type") == "wallet_balance_updated"
        ]
        self.assertEqual(len(balance_frames), 1)
        self.assertEqual(
            balance_frames[0]["entry_type"], LedgerEntry.EntryType.PACKAGE_LOCK
        )
        self.assertEqual(balance_frames[0]["available_balance"], "0.00")
        self.assertEqual(balance_frames[0]["package_balance"], "95.00")

        # Exactly ONE topup_status_updated WS frame with package_activated outcome
        status_frames = [
            p for _, p in ws_events if p.get("type") == "topup_status_updated"
        ]
        self.assertEqual(len(status_frames), 1)
        self.assertEqual(status_frames[0]["fulfillment_outcome"], "package_activated")
        self.assertEqual(status_frames[0]["student_package_id"], pkg.id)
        self.assertTrue(status_frames[0]["redirect_url"])

        # Exactly ONE unified in-app Notification (no duplicate TOPUP_CREDITED + PACKAGE_ACTIVATED)
        notifs = list(Notification.objects.filter(recipient=self.student))
        self.assertEqual(len(notifs), 1)
        self.assertEqual(notifs[0].event_type, Notification.EventType.PACKAGE_ACTIVATED)
        self.assertIn("5-Lesson Pack (50 min)", notifs[0].message)

        # Exactly ONE unified receipt email
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.student.email])
        self.assertIn("5-Lesson Pack (50 min)", mail.outbox[0].body)

        # Idempotent retry does not double-mint or double-lock
        mark_payment_successful(payment=payment)
        self.assertEqual(StudentPackage.objects.filter(source_order=order).count(), 1)

    def test_on_chain_underpayment_above_dust_credits_wallet_and_triggers_package_fallback(
        self,
    ):
        from packages.services import initiate_package_checkout
        from payments.services import mark_payment_successful

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("40.00"),
            idempotency_key="seed-underpay-40",
            reference_id="seed-u40",
            description="Prior balance",
        )
        # Expected shortfall is 55.00; student sends 10.00 (> $1.00 dust, < $55.00)
        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.offer.id,
        )
        txhash = "0x" + "b2" * 32
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("10.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("10.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
            raw_metadata={"review_reason": "underpayment"},
        )

        ws_events = []
        with patch(
            "notifications.services._broadcast_user_group_event",
            side_effect=lambda payload, user_id, label: ws_events.append(
                (user_id, payload)
            ),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                mark_payment_successful(payment=payment)

        # No package minted; 40.00 + 10.00 = 50.00 safely in available_balance
        self.assertEqual(StudentPackage.objects.filter(source_order=order).count(), 0)
        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("50.00"))
        self.assertEqual(wallet.package_balance, Decimal("0.00"))
        self.assertEqual(wallet.available_balance, Decimal("50.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

        balance_frames = [
            p for _, p in ws_events if p.get("type") == "wallet_balance_updated"
        ]
        self.assertEqual(len(balance_frames), 1)
        self.assertEqual(balance_frames[0]["available_balance"], "50.00")

        status_frames = [
            p for _, p in ws_events if p.get("type") == "topup_status_updated"
        ]
        self.assertEqual(len(status_frames), 1)
        self.assertEqual(status_frames[0]["fulfillment_outcome"], "package_fallback")

        notifs = list(Notification.objects.filter(recipient=self.student))
        self.assertEqual(len(notifs), 1)
        self.assertEqual(notifs[0].event_type, Notification.EventType.TOPUP_CREDITED)
        self.assertIn("available balance", notifs[0].message.lower())

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("50.00", mail.outbox[0].body)

    def test_late_order_beyond_grace_window_falls_back_to_available_balance(self):
        from packages.services import initiate_package_checkout
        from payments.services import mark_payment_successful

        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.offer.id,
        )
        # Simulate order expired 30 hours ago (past 24h ORDER_GRACE_HOURS)
        Order.objects.filter(pk=order.pk).update(
            status=Order.Status.EXPIRED,
            expires_at=timezone.now() - timedelta(hours=30),
        )
        order.refresh_from_db()

        txhash = "0x" + "c3" * 32
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:{txhash}:0",
            txhash=txhash,
            log_index=0,
            gross_amount=Decimal("95.00"),
            fee_amount=Decimal("0.00"),
            net_amount=Decimal("95.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
        )
        with self.captureOnCommitCallbacks(execute=True):
            mark_payment_successful(payment=payment)

        self.assertEqual(StudentPackage.objects.filter(source_order=order).count(), 0)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.available_balance, Decimal("95.00"))
        self.assertEqual(wallet.package_balance, Decimal("0.00"))
        payment.refresh_from_db()
        self.assertEqual(
            payment.raw_metadata.get("fulfillment_outcome"), "package_fallback"
        )


class ManualTopUpOfferIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.teacher_user = User.objects.create_user(
            username="teacher_manual_offer",
            email="teacher_manual_offer@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.save()
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        self.student = User.objects.create_user(
            username="student_manual_offer",
            email="student_manual_offer@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.other_student = User.objects.create_user(
            username="other_student_manual_offer",
            email="other_student_manual_offer@example.com",
            password="password123",
            role=User.Role.STUDENT,
            is_email_verified=True,
        )
        self.teacher_client = self.client_class()
        self.teacher_client.force_login(self.teacher_user)

        self.public_offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )  # total = $95.00
        self.private_offer = PackageOffer.objects.create(
            tenant=self.tenant,
            teacher=self.teacher,
            title="Private 2-Pack",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=50,
            lesson_count=2,
            pricing_mode=PackageOffer.PricingMode.FIXED_PRICE,
            fixed_total_price=Decimal("30.00"),
            visibility=PackageOffer.Visibility.PRIVATE,
        )
        self.private_offer.eligible_students.add(self.student)

    def test_teacher_finance_exposes_optional_target_offer_and_validates_offer_constraints(
        self,
    ):
        from payments.forms import ManualTopUpForm

        resp = self.teacher_client.get(reverse("payments:teacher_finance"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="manualTopupTargetOffer"')
        self.assertContains(resp, 'id="manualTopupOfferData"')
        self.assertIn("target_offer", ManualTopUpForm(tenant=self.tenant).fields)

        # General verified single-lesson coordination ($5.00 >= $1.00) valid without target_offer
        valid_form = ManualTopUpForm(
            data={
                "student": str(self.student.id),
                "amount": "5.00",
                "reference_id": "form-single-5",
            },
            tenant=self.tenant,
        )
        self.assertTrue(valid_form.is_valid(), valid_form.errors)

        # Under $1.00 rejected
        dust_form = ManualTopUpForm(
            data={
                "student": str(self.student.id),
                "amount": "0.99",
                "reference_id": "form-dust-99",
            },
            tenant=self.tenant,
        )
        self.assertFalse(dust_form.is_valid())
        self.assertIn("amount", dust_form.errors)

        # Insufficient combined balance rejected cleanly in POST
        low_res = self.teacher_client.post(
            reverse("payments:manual_topup"),
            {
                "student": str(self.other_student.id),
                "target_offer": str(self.public_offer.id),
                "amount": "10.00",
                "reference_id": "low-combined-10",
                "idempotency_key": "00000000-0000-4000-8000-000000000501",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(low_res.status_code, 400)
        self.assertIn("amount", low_res.json()["errors"])

        # Unauthorized PRIVATE offer rejected in POST
        priv_res = self.teacher_client.post(
            reverse("payments:manual_topup"),
            {
                "student": str(self.other_student.id),
                "target_offer": str(self.private_offer.id),
                "amount": "30.00",
                "reference_id": "unauth-priv-30",
                "idempotency_key": "00000000-0000-4000-8000-000000000502",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(priv_res.status_code, 400)
        self.assertIn("target_offer", priv_res.json()["errors"])

        # Authorized offer + full amount activates package atomically
        with self.captureOnCommitCallbacks(execute=True):
            ok_res = self.teacher_client.post(
                reverse("payments:manual_topup"),
                {
                    "student": str(self.student.id),
                    "target_offer": str(self.public_offer.id),
                    "amount": "95.00",
                    "reference_id": "full-pack-95",
                    "idempotency_key": "00000000-0000-4000-8000-000000000503",
                },
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(ok_res.status_code, 200)
        payload = ok_res.json()
        self.assertTrue(payload["success"])
        self.assertIsNotNone(payload.get("student_package_id"))
        self.assertTrue(
            StudentPackage.objects.filter(
                id=payload["student_package_id"],
                tenant=self.tenant,
                student=self.student,
                source_offer=self.public_offer,
            ).exists()
        )

    def test_manual_topup_service_exact_shortfall_below_min_topup(self):
        from payments.services import process_manual_topup

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("90.00"),
            idempotency_key="seed-manual-90",
            reference_id="seed-m90",
            description="Seed 90",
        )
        # Service still supports explicit target_offer with $5.00 shortfall (< $20.00 min)
        with self.captureOnCommitCallbacks(execute=True):
            payment = process_manual_topup(
                tenant=self.tenant,
                student=self.student,
                amount=Decimal("5.00"),
                reference_id="bank_shortfall_5",
                admin_user=self.teacher_user,
                target_offer=self.public_offer,
            )

        self.assertEqual(payment.status, Payment.Status.COMPLETED)
        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("95.00"))
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("0.00"))

        pkg = StudentPackage.objects.get(
            tenant=self.tenant, student=self.student, source_offer=self.public_offer
        )
        self.assertEqual(pkg.total_paid, Decimal("95.00"))
        self.assertEqual(pkg.total_credits, 5)
        self.assertIsNone(pkg.source_order)
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_manual_topup_overpayment_leaves_remainder_in_available_balance(self):
        from payments.services import process_manual_topup

        with self.captureOnCommitCallbacks(execute=True):
            payment = process_manual_topup(
                tenant=self.tenant,
                student=self.student,
                amount=Decimal("120.00"),
                reference_id="bank_overpay_120",
                admin_user=self.teacher_user,
                target_offer=self.public_offer,
            )
        self.assertEqual(payment.status, Payment.Status.COMPLETED)
        self.assertIn("student_package_id", payment.raw_metadata or {})

        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.settled_balance, Decimal("120.00"))
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("25.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_manual_topup_offer_validation_rejects_zero_insufficient_and_private(self):
        from payments.services import process_manual_topup

        # $0.00 blocked even when wallet already covers offer
        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("100.00"),
            idempotency_key="seed-manual-zero-100",
            reference_id="seed-mz100",
            description="Seed 100",
        )
        with self.assertRaises(ValidationError):
            process_manual_topup(
                tenant=self.tenant,
                student=self.student,
                amount=Decimal("0.00"),
                reference_id="bank_zero_svc",
                admin_user=self.teacher_user,
                target_offer=self.public_offer,
            )

        # Insufficient combined balance blocked (other_student has $0 + $50 < $95)
        with self.assertRaises(ValidationError):
            process_manual_topup(
                tenant=self.tenant,
                student=self.other_student,
                amount=Decimal("50.00"),
                reference_id="bank_low_50_svc",
                admin_user=self.teacher_user,
                target_offer=self.public_offer,
            )

        # Unauthorized PRIVATE offer blocked for other_student even with sufficient amount
        with self.assertRaises(ValidationError):
            process_manual_topup(
                tenant=self.tenant,
                student=self.other_student,
                amount=Decimal("30.00"),
                reference_id="bank_priv_unauth_svc",
                admin_user=self.teacher_user,
                target_offer=self.private_offer,
            )

    def test_single_lesson_trial_auto_credit_and_rollback_safety(self):
        from packages.services import initiate_single_lesson_checkout
        from payments.providers.crypto_usdt import verify_crypto_payment
        from payments.providers.crypto_usdt.services import submit_txid_for_order
        from payments.services import mark_payment_successful
        from payments.tests.test_txid_verification_routing import (
            make_transfer_log,
            make_verifier,
            usdt_raw,
        )

        self.teacher.offers_trial = True
        self.teacher.trial_price = Decimal("5.00")
        self.teacher.save(update_fields=["offers_trial", "trial_price"])
        self.tenant.teacher_profile.refresh_from_db()
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address="0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
            status=PaymentAddress.Status.ACTIVE,
        )
        TenantPaymentAccount.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            ingestion_enabled=True,
        )
        # Prior completed crypto deposit so student passes first-deposit gate
        Payment.objects.create(
            tenant=self.tenant,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'7' * 64}:0",
            txhash="0x" + "7" * 64,
            log_index=0,
            gross_amount=Decimal("20.00"),
            net_amount=Decimal("20.00"),
            currency="USD",
            status=Payment.Status.COMPLETED,
        )

        order = initiate_single_lesson_checkout(
            tenant=self.tenant,
            student=self.student,
            target_lesson_option="trial",
        )
        txhash = "0x" + "d4" * 32
        res = submit_txid_for_order(
            tenant=self.tenant,
            student=self.student,
            order=order,
            raw_txhash=txhash,
        )
        verifier = make_verifier(
            block_time=order.created_at + timedelta(minutes=1),
            logs=[make_transfer_log(log_index=0, raw_uint256=usdt_raw("5.00"))],
        )

        ws_events = []
        with self.settings(AUTO_CREDIT_ENABLED=True):
            with patch(
                "notifications.services._broadcast_user_group_event",
                side_effect=lambda payload, user_id, label: ws_events.append(
                    (user_id, payload)
                ),
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    verify_crypto_payment(payment=res.payment, verifier=verifier)

        res.payment.refresh_from_db()
        self.assertEqual(res.payment.status, Payment.Status.COMPLETED)
        self.assertEqual(
            res.payment.raw_metadata.get("fulfillment_outcome"),
            "single_lesson_ready",
        )
        self.assertEqual(StudentPackage.objects.count(), 0)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.available_balance, Decimal("5.00"))

        status_frames = [
            p for _, p in ws_events if p.get("type") == "topup_status_updated"
        ]
        self.assertEqual(len(status_frames), 1)
        self.assertEqual(status_frames[0]["fulfillment_outcome"], "single_lesson_ready")
        self.assertIn("lesson_option=trial", status_frames[0]["redirect_url"])
        self.assertEqual(len(mail.outbox), 1)

        # Rollback suppresses WS, notifications, and email for PACKAGE_CHECKOUT
        pkg_order = Order.objects.create(
            tenant=self.tenant,
            student=self.student,
            amount=Decimal("90.00"),
            currency="USD",
            status=Order.Status.PENDING,
            order_purpose=Order.Purpose.PACKAGE_CHECKOUT,
            target_offer=self.public_offer,
            locked_checkout_snapshot={
                "offer_id": self.public_offer.id,
                "title": self.public_offer.title,
                "lesson_format": self.public_offer.lesson_format,
                "duration_minutes": self.public_offer.duration_minutes,
                "lesson_count": self.public_offer.lesson_count,
                "total_price": "95.00",
                "regular_unit_price": "20.00",
                "validity_days": 90,
                "currency": "USD",
            },
            idempotency_key="rollback-pkg-order",
            expires_at=timezone.now() + timedelta(hours=24),
        )
        rollback_payment = Payment.objects.create(
            tenant=self.tenant,
            order=pkg_order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'e' * 64}:0",
            txhash="0x" + "e" * 64,
            log_index=0,
            gross_amount=Decimal("90.00"),
            net_amount=Decimal("90.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        mail.outbox.clear()
        ws_events.clear()
        Notification.objects.all().delete()

        class _Boom(Exception):
            pass

        with self.assertRaises(_Boom):
            with patch(
                "notifications.services._broadcast_user_group_event",
                side_effect=lambda payload, user_id, label: ws_events.append(
                    (user_id, payload)
                ),
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    with transaction.atomic():
                        mark_payment_successful(payment=rollback_payment)
                        raise _Boom("rollback")

        self.assertEqual(ws_events, [])
        self.assertEqual(Notification.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(
            StudentPackage.objects.filter(source_order=pkg_order).count(), 0
        )


class PackageCheckoutConcurrencyTests(TransactionTestCase):
    """
    Multi-threaded PostgreSQL concurrency tests for double-buy prevention,
    unique_student_package_per_source_order double-mint protection, and
    wallet spend races during async crypto confirmation.
    """

    VALID_ADDRESS = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"

    def setUp(self):
        self.teacher_user = User.objects.create_user(
            username="teacher_pkg_conc",
            email="teacher_pkg_conc@example.com",
            password="password123",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.teacher = self.teacher_user.teacher_profile
        self.teacher.lesson_price = Decimal("20.00")
        self.teacher.save(update_fields=["lesson_price"])
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher)
        self.tenant.payments_enabled = True
        self.tenant.save(update_fields=["payments_enabled"])

        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.VALID_ADDRESS,
            status=PaymentAddress.Status.ACTIVE,
        )
        self.student = User.objects.create_user(
            username="student_pkg_conc",
            email="student_pkg_conc@example.com",
            password="password123",
            role=User.Role.STUDENT,
            first_name="Alice",
            is_email_verified=True,
        )
        self.offer = PackageOffer.objects.get(
            tenant=self.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=50,
            lesson_count=5,
        )  # 5 * 19.00 = 95.00

    def test_concurrent_double_buy_from_wallet_permits_only_one_purchase(self):
        from packages.services import purchase_package_from_wallet

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("100.00"),
            idempotency_key="conc-double-buy-100",
            reference_id="conc-100",
            description="Seed 100",
        )

        barrier = threading.Barrier(2)
        successes = []
        failures = []
        unexpected = []
        lock = threading.Lock()

        def _worker():
            try:
                barrier.wait(timeout=10.0)
                pkg = purchase_package_from_wallet(
                    tenant=self.tenant,
                    student=self.student,
                    offer_id=self.offer.id,
                )
                with lock:
                    successes.append(pkg.id)
            except InsufficientBalanceError as exc:
                with lock:
                    failures.append(exc)
            except Exception as exc:  # pragma: no cover
                with lock:
                    unexpected.append(exc)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(_worker) for _ in range(2)]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(unexpected, [])
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(
            StudentPackage.objects.filter(
                tenant=self.tenant, student=self.student
            ).count(),
            1,
        )
        wallet.refresh_from_db()
        self.assertEqual(wallet.settled_balance, Decimal("100.00"))
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("5.00"))
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_concurrent_auto_fulfill_retries_prevent_double_mint_per_source_order(self):
        from packages.services import initiate_package_checkout
        from payments.services import mark_payment_successful

        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.offer.id,
        )
        p1 = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'f1' * 32}:0",
            txhash="0x" + "f1" * 32,
            log_index=0,
            gross_amount=Decimal("95.00"),
            net_amount=Decimal("95.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )
        p2 = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'f2' * 32}:0",
            txhash="0x" + "f2" * 32,
            log_index=0,
            gross_amount=Decimal("95.00"),
            net_amount=Decimal("95.00"),
            currency="USD",
            status=Payment.Status.NEEDS_REVIEW,
        )

        barrier = threading.Barrier(2)
        results = []
        unexpected = []
        lock = threading.Lock()

        def _worker(payment_id: int):
            try:
                barrier.wait(timeout=10.0)
                p = Payment.objects.get(pk=payment_id)
                completed = mark_payment_successful(payment=p)
                with lock:
                    results.append(completed.id)
            except Exception as exc:  # pragma: no cover
                with lock:
                    unexpected.append(exc)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(_worker, p1.id),
                executor.submit(_worker, p2.id),
            ]
            for future in as_completed(futures):
                future.result()

        self.assertEqual(unexpected, [])
        self.assertEqual(len(results), 2)
        # unique_student_package_per_source_order guarantees at most 1 package per Order
        self.assertEqual(StudentPackage.objects.filter(source_order=order).count(), 1)
        wallet = Wallet.objects.get(tenant=self.tenant, user=self.student)
        self.assertEqual(wallet.package_balance, Decimal("95.00"))
        self.assertEqual(wallet.available_balance, Decimal("95.00"))
        p1.refresh_from_db()
        p2.refresh_from_db()
        outcomes = sorted(
            [
                p1.raw_metadata.get("fulfillment_outcome"),
                p2.raw_metadata.get("fulfillment_outcome"),
            ]
        )
        self.assertEqual(outcomes, ["package_activated", "package_fallback"])
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

    def test_concurrent_wallet_spend_race_while_crypto_order_confirms(self):
        from packages.services import initiate_package_checkout
        from payments.services import mark_payment_successful

        wallet = get_or_create_wallet(
            tenant=self.tenant, user=self.student, currency="USD"
        )
        credit_wallet(
            tenant=self.tenant,
            wallet=wallet,
            amount=Decimal("40.00"),
            idempotency_key="conc-race-40",
            reference_id="conc-r40",
            description="Prior balance",
        )
        order = initiate_package_checkout(
            tenant=self.tenant,
            student=self.student,
            offer_id=self.offer.id,
        )  # Shortfall $55.00
        payment = Payment.objects.create(
            tenant=self.tenant,
            order=order,
            claimed_by=self.student,
            provider="crypto_usdt",
            external_id=f"bsc_usdt:0x{'f3' * 32}:0",
            txhash="0x" + "f3" * 32,
            log_index=0,
            gross_amount=Decimal("55.00"),
            net_amount=Decimal("55.00"),
            currency="USD",
            status=Payment.Status.PENDING_VERIFICATION,
        )

        # Thread A spends $30.00 first, then Thread B runs mark_payment_successful
        spend_committed = threading.Event()
        unexpected = []

        def _spend_worker():
            try:
                w = Wallet.objects.get(pk=wallet.pk)
                reserve_funds(
                    tenant=self.tenant,
                    wallet=w,
                    amount=Decimal("30.00"),
                    idempotency_key="conc-spend-30",
                    reference_id="conc-spend-30",
                    description="Concurrent lesson reserve",
                )
                spend_committed.set()
            except Exception as exc:  # pragma: no cover
                unexpected.append(exc)
            finally:
                connection.close()

        def _crypto_worker():
            try:
                spend_committed.wait(timeout=10.0)
                p = Payment.objects.get(pk=payment.pk)
                mark_payment_successful(payment=p)
            except Exception as exc:  # pragma: no cover
                unexpected.append(exc)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            f1 = executor.submit(_spend_worker)
            f2 = executor.submit(_crypto_worker)
            f1.result()
            f2.result()

        self.assertEqual(unexpected, [])
        self.assertEqual(StudentPackage.objects.filter(source_order=order).count(), 0)
        wallet.refresh_from_db()
        # 40 + 55 = 95 settled; 30 reserved; 0 package; 65 available
        self.assertEqual(wallet.settled_balance, Decimal("95.00"))
        self.assertEqual(wallet.reserved_balance, Decimal("30.00"))
        self.assertEqual(wallet.package_balance, Decimal("0.00"))
        self.assertEqual(wallet.available_balance, Decimal("65.00"))
        payment.refresh_from_db()
        self.assertEqual(
            payment.raw_metadata.get("fulfillment_outcome"), "package_fallback"
        )
        self.assertEqual(
            payment.raw_metadata.get("fallback_reason"), "insufficient_balance"
        )
        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])
