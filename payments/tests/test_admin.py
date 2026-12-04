from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Tenant, TermsAcceptance
from payments.models import (
    BlockchainScanState,
    Order,
    Payment,
    PaymentAddress,
    Payout,
    TenantPaymentAccount,
)
from wallet.models import Wallet

User = get_user_model()


class ReadOnlyAdminTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.superuser = User.objects.create_superuser(
            username="admin_user",
            email="admin@example.com",
            password="adminpassword",
        )
        self.staff_user = User.objects.create_user(
            username="staff_user",
            email="staff@example.com",
            password="staffpassword",
            is_staff=True,
        )

    def test_financial_models_registered_and_read_only(self):
        models_to_test = [
            Tenant,
            PaymentAddress,
            TermsAcceptance,
            Wallet,
            Order,
            Payment,
            Payout,
            TenantPaymentAccount,
            BlockchainScanState,
        ]

        for model in models_to_test:
            with self.subTest(model=model.__name__):
                self.assertIn(
                    model,
                    admin.site._registry,
                    f"{model.__name__} is not registered in django.contrib.admin",
                )
                model_admin = admin.site._registry[model]

                for user in [self.superuser, self.staff_user]:
                    request = self.factory.get("/")
                    request.user = user

                    self.assertFalse(
                        model_admin.has_add_permission(request),
                        f"{model.__name__} allows add permission for {user.username}",
                    )
                    self.assertFalse(
                        model_admin.has_change_permission(request),
                        f"{model.__name__} allows change permission for {user.username}",
                    )
                    self.assertFalse(
                        model_admin.has_delete_permission(request),
                        f"{model.__name__} allows delete permission for {user.username}",
                    )

    def test_crypto_audit_fields_exposed_in_read_only_admin(self):
        order_admin = admin.site._registry[Order]
        payment_admin = admin.site._registry[Payment]
        scan_admin = admin.site._registry[BlockchainScanState]

        self.assertIn("txid_attempt_count", order_admin.list_display)
        for field_name in (
            "claim_declined_at",
            "claim_declined_by",
            "claim_decline_reason",
        ):
            self.assertIn(field_name, order_admin.list_display)
            self.assertIn(field_name, order_admin.readonly_fields)
        for field_name in ("txhash", "log_index", "reviewed_by", "reviewed_at"):
            self.assertIn(field_name, payment_admin.list_display)
        self.assertIn("txhash", payment_admin.search_fields)

        for field_name in (
            "provider",
            "last_scanned_block",
            "last_scanned_block_time",
            "last_scanned_at",
            "locked_until",
            "consecutive_failures",
        ):
            self.assertIn(field_name, scan_admin.list_display)

        self.client.force_login(self.superuser)
        for url_name in (
            "admin:payments_order_changelist",
            "admin:payments_payment_changelist",
            "admin:payments_blockchainscanstate_changelist",
        ):
            response = self.client.get(reverse(url_name))
            self.assertEqual(response.status_code, 200)
