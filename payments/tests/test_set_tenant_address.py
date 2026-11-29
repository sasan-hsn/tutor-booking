from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from payments.models import PaymentAddress


class SetTenantAddressCommandTests(TestCase):
    ADDR_1 = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
    ADDR_2 = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"

    def setUp(self):
        self.teacher = User.objects.create_user(
            username="teacher_set_addr",
            email="teacher_set_addr@example.com",
            password="CorrectPassword123!",
            role=User.Role.TEACHER,
            first_name="Mary",
            is_email_verified=True,
        )
        self.tenant = Tenant.objects.get(teacher_profile=self.teacher.teacher_profile)

        self.other_teacher = User.objects.create_user(
            username="other_teacher_set_addr",
            email="other_teacher_set_addr@example.com",
            password="CorrectPassword123!",
            role=User.Role.TEACHER,
            is_email_verified=True,
        )
        self.other_tenant = Tenant.objects.get(
            teacher_profile=self.other_teacher.teacher_profile
        )

    def test_first_address_activates_immediately_with_eip55_normalization(self):
        out = StringIO()
        before = timezone.now()
        with self.captureOnCommitCallbacks(execute=True):
            call_command(
                "set_tenant_address",
                tenant_id=self.tenant.id,
                address=self.ADDR_1.lower(),
                stdout=out,
            )
        after = timezone.now()

        addr = PaymentAddress.objects.get(tenant=self.tenant)
        self.assertEqual(addr.provider, "crypto_usdt")
        self.assertEqual(addr.address, self.ADDR_1)
        self.assertEqual(addr.status, PaymentAddress.Status.ACTIVE)
        self.assertIsNotNone(addr.activates_at)
        self.assertGreaterEqual(addr.activates_at, before)
        self.assertLessEqual(addr.activates_at, after)

        output = out.getvalue()
        self.assertIn(self.ADDR_1, output)
        self.assertIn("ACTIVE", output)

    def test_subsequent_address_enters_24h_cooldown_and_sends_security_alert(self):
        PaymentAddress.objects.create(
            tenant=self.tenant,
            provider="crypto_usdt",
            address=self.ADDR_1,
            status=PaymentAddress.Status.ACTIVE,
            activates_at=timezone.now() - timedelta(days=2),
        )

        mail.outbox.clear()
        out = StringIO()
        before = timezone.now()
        with self.captureOnCommitCallbacks(execute=True):
            call_command(
                "set_tenant_address",
                tenant_id=self.tenant.id,
                address=self.ADDR_2,
                stdout=out,
            )
        after = timezone.now()

        pending = PaymentAddress.objects.get(tenant=self.tenant, address=self.ADDR_2)
        self.assertEqual(pending.status, PaymentAddress.Status.PENDING_ACTIVATION)
        self.assertGreaterEqual(
            pending.activates_at, before + timedelta(hours=24) - timedelta(seconds=5)
        )
        self.assertLessEqual(
            pending.activates_at, after + timedelta(hours=24) + timedelta(seconds=5)
        )
        self.assertIn("PENDING_ACTIVATION", out.getvalue())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.teacher.email])

    def test_nonexistent_tenant_raises_command_error(self):
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "set_tenant_address",
                tenant_id=999999,
                address=self.ADDR_1,
            )
        self.assertIn("does not exist", str(ctx.exception).lower())

    def test_invalid_address_checksum_raises_command_error(self):
        bad_checksum = "0x5aaeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
        with self.assertRaises(CommandError):
            call_command(
                "set_tenant_address",
                tenant_id=self.tenant.id,
                address=bad_checksum,
            )
        self.assertEqual(PaymentAddress.objects.filter(tenant=self.tenant).count(), 0)

    def test_cross_tenant_duplicate_address_raises_command_error(self):
        PaymentAddress.objects.create(
            tenant=self.other_tenant,
            provider="crypto_usdt",
            address=self.ADDR_1,
            status=PaymentAddress.Status.ACTIVE,
        )
        with self.assertRaises(CommandError) as ctx:
            call_command(
                "set_tenant_address",
                tenant_id=self.tenant.id,
                address=self.ADDR_1,
            )
        self.assertIn("already registered", str(ctx.exception).lower())
