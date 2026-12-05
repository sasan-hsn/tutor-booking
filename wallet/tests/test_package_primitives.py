from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.models import Tenant, User
from booking.models import Booking
from packages.models import PackageOffer, StudentPackage
from wallet.exceptions import (
    InsufficientBalanceError,
    InvalidAmountError,
    InvalidEntryTypeError,
    WalletFrozenError,
)
from wallet.models import LedgerEntry, Wallet
from wallet.services import (
    attach_student_ledger_display_fields,
    audit_wallet,
    classify_student_ledger_entry,
    compute_expected_balances,
    consume_package_funds,
    credit_wallet,
    get_entry_types_for_student_category,
    get_or_create_wallet,
    lock_package_funds,
    reconcile_wallet_balances,
    release_package_funds,
    repair_wallet_cache,
    waive_package_funds,
)


class WalletPackagePrimitivesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="wp_teacher",
            email="wp_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.student = User.objects.create_user(
            username="wp_student",
            email="wp_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )
        cls.offer = PackageOffer.objects.filter(
            tenant=cls.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
        ).first()

    def setUp(self):
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("100.00"),
            idempotency_key="wp-init-credit",
            reference_id="wp-init",
            description="Initial deposit",
        )

    def test_lock_consume_release_waive_package_funds_lifecycle(self):
        # 1. Lock $90.00 into package_balance
        lock_entry = lock_package_funds(
            self.wallet,
            Decimal("90.00"),
            idempotency_key="tenant:1:package:10:lock",
            description="Purchase 5-Lesson Pack",
            metadata={"package_id": 10},
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.settled_balance, Decimal("100.00"))
        self.assertEqual(self.wallet.reserved_balance, Decimal("0.00"))
        self.assertEqual(self.wallet.package_balance, Decimal("90.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("10.00"))
        self.assertEqual(lock_entry.entry_type, LedgerEntry.EntryType.PACKAGE_LOCK)
        self.assertEqual(lock_entry.package_after, Decimal("90.00"))
        self.assertEqual(lock_entry.settled_after, Decimal("100.00"))

        # 2. Consume $18.00 for booking
        start_at = timezone.now() + timedelta(days=2)
        booking = Booking.objects.create(
            student=self.student,
            teacher=self.teacher,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=50),
            duration_minutes=50,
            price=Decimal("18.00"),
            payment_status=Booking.PaymentStatus.CONSUMED,
            held_amount=Decimal("18.00"),
        )
        consume_entry = consume_package_funds(
            self.wallet,
            Decimal("18.00"),
            idempotency_key=f"tenant:{self.tenant.id}:booking:{booking.id}:settle",
            description="Package lesson completed",
            entry_type=LedgerEntry.EntryType.PACKAGE_CONSUME,
            booking=booking,
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.settled_balance, Decimal("82.00"))
        self.assertEqual(self.wallet.package_balance, Decimal("72.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("10.00"))
        self.assertEqual(
            consume_entry.entry_type, LedgerEntry.EntryType.PACKAGE_CONSUME
        )
        self.assertEqual(consume_entry.reference_id, f"booking_{booking.id}")
        self.assertEqual(consume_entry.package_after, Decimal("72.00"))

        # 3. Waive $18.00 back into package_balance + settled_balance
        waive_entry = waive_package_funds(
            self.wallet,
            Decimal("18.00"),
            idempotency_key=f"tenant:{self.tenant.id}:booking:{booking.id}:waiver",
            description="Goodwill waiver",
            booking=booking,
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.settled_balance, Decimal("100.00"))
        self.assertEqual(self.wallet.package_balance, Decimal("90.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("10.00"))
        self.assertEqual(waive_entry.entry_type, LedgerEntry.EntryType.PACKAGE_WAIVER)
        self.assertEqual(waive_entry.package_after, Decimal("90.00"))

        # 4. Clawback $2.00 + Release $70.00
        clawback_entry = consume_package_funds(
            self.wallet,
            Decimal("2.00"),
            idempotency_key="tenant:1:package:10:clawback",
            description="Discount clawback",
            entry_type=LedgerEntry.EntryType.PACKAGE_CLAWBACK,
            metadata={"package_id": 10},
        )
        release_entry = release_package_funds(
            self.wallet,
            Decimal("70.00"),
            idempotency_key="tenant:1:package:10:release",
            description="Package cancellation refund",
            metadata={"package_id": 10},
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.settled_balance, Decimal("98.00"))
        self.assertEqual(self.wallet.package_balance, Decimal("18.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("80.00"))
        self.assertEqual(
            clawback_entry.entry_type, LedgerEntry.EntryType.PACKAGE_CLAWBACK
        )
        self.assertEqual(
            release_entry.entry_type, LedgerEntry.EntryType.PACKAGE_RELEASE
        )

        # 5. Forfeit remaining $18.00
        forfeit_entry = consume_package_funds(
            self.wallet,
            Decimal("18.00"),
            idempotency_key="tenant:1:package:10:forfeit",
            description="Expired package forfeit",
            entry_type=LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
            metadata={"package_id": 10},
        )
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.settled_balance, Decimal("80.00"))
        self.assertEqual(self.wallet.package_balance, Decimal("0.00"))
        self.assertEqual(self.wallet.available_balance, Decimal("80.00"))
        self.assertEqual(
            forfeit_entry.entry_type, LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT
        )

    def test_package_primitives_validation_guards_and_ws_toggle(self):
        # Zero / negative rejected
        with self.assertRaises(InvalidAmountError):
            lock_package_funds(
                self.wallet,
                Decimal("0.00"),
                idempotency_key="zero-lock",
                description="Zero",
            )
        with self.assertRaises(InvalidAmountError):
            consume_package_funds(
                self.wallet,
                Decimal("-1.00"),
                idempotency_key="neg-consume",
                description="Neg",
            )

        # Invalid entry_type on consume_package_funds
        with self.assertRaises(InvalidEntryTypeError):
            consume_package_funds(
                self.wallet,
                Decimal("10.00"),
                idempotency_key="bad-type",
                description="Bad type",
                entry_type=LedgerEntry.EntryType.PACKAGE_LOCK,
            )

        # Insufficient available_balance for lock
        with self.assertRaises(InsufficientBalanceError):
            lock_package_funds(
                self.wallet,
                Decimal("100.01"),
                idempotency_key="over-lock",
                description="Too much",
            )

        # Insufficient package_balance for consume / release
        with self.assertRaises(InsufficientBalanceError):
            consume_package_funds(
                self.wallet,
                Decimal("1.00"),
                idempotency_key="empty-consume",
                description="Empty",
            )
        with self.assertRaises(InsufficientBalanceError):
            release_package_funds(
                self.wallet,
                Decimal("1.00"),
                idempotency_key="empty-release",
                description="Empty",
            )

        # emit_ws_event=False suppresses WS push
        with patch("wallet.services.schedule_wallet_balance_updated") as mock_ws:
            lock_package_funds(
                self.wallet,
                Decimal("20.00"),
                idempotency_key="silent-lock",
                description="Silent lock",
                emit_ws_event=False,
            )
            mock_ws.assert_not_called()

        # Duplicate idempotency_key fails cleanly
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                lock_package_funds(
                    self.wallet,
                    Decimal("10.00"),
                    idempotency_key="silent-lock",
                    description="Dup key",
                )

        # Frozen wallet blocks lock, permits consume & waive
        self.wallet.is_frozen = True
        self.wallet.save(update_fields=["is_frozen"])
        with self.assertRaises(WalletFrozenError):
            lock_package_funds(
                self.wallet,
                Decimal("10.00"),
                idempotency_key="frozen-lock",
                description="Frozen",
            )
        consume_package_funds(
            self.wallet,
            Decimal("20.00"),
            idempotency_key="frozen-consume",
            description="Frozen consume",
        )
        waive_package_funds(
            self.wallet,
            Decimal("20.00"),
            idempotency_key="frozen-waive",
            description="Frozen waive",
        )

    def test_student_ledger_display_computes_available_after_with_package_after(self):
        lock_package_funds(
            self.wallet,
            Decimal("40.00"),
            idempotency_key="disp-lock-40",
            description="Lock 40",
            metadata={"package_id": 1},
        )
        entries = list(self.wallet.entries.order_by("id"))
        attach_student_ledger_display_fields(entries, ZoneInfo("UTC"))

        lock_entry = entries[-1]
        self.assertEqual(lock_entry.available_after, Decimal("60.00"))
        self.assertEqual(lock_entry.student_display.category, "PACKAGE")
        self.assertEqual(lock_entry.student_display.impact_direction, "negative")
        self.assertEqual(lock_entry.student_display.formatted_impact, "-$40.00")
        self.assertEqual(lock_entry.student_description, "Lesson Package Purchase")

        rel_entry = release_package_funds(
            self.wallet,
            Decimal("10.00"),
            idempotency_key="disp-rel-10",
            description="Release 10",
            metadata={"package_id": 1},
        )
        attach_student_ledger_display_fields([rel_entry], ZoneInfo("UTC"))
        self.assertEqual(rel_entry.student_description, "Package Cancellation Release")

        self.assertEqual(
            set(get_entry_types_for_student_category("PACKAGE")),
            {
                LedgerEntry.EntryType.PACKAGE_LOCK,
                LedgerEntry.EntryType.PACKAGE_CONSUME,
                LedgerEntry.EntryType.PACKAGE_CLAWBACK,
                LedgerEntry.EntryType.PACKAGE_RELEASE,
                LedgerEntry.EntryType.PACKAGE_WAIVER,
                LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
            },
        )
        rel_disp = classify_student_ledger_entry(
            entry_type=LedgerEntry.EntryType.PACKAGE_RELEASE,
            amount=Decimal("25.00"),
        )
        self.assertEqual(rel_disp.impact_direction, "positive")
        self.assertEqual(rel_disp.formatted_impact, "+$25.00")


class WalletPackageReconciliationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher_user = User.objects.create_user(
            username="rec_teacher",
            email="rec_teacher@example.com",
            password="testpassword123",
            role=User.Role.TEACHER,
        )
        cls.teacher = cls.teacher_user.teacher_profile
        cls.tenant = Tenant.objects.get(teacher_profile=cls.teacher)
        cls.student = User.objects.create_user(
            username="rec_student",
            email="rec_student@example.com",
            password="testpassword123",
            role=User.Role.STUDENT,
        )
        cls.offer = PackageOffer.objects.filter(
            tenant=cls.tenant,
            offer_kind=PackageOffer.OfferKind.STANDARD,
        ).first()

    def setUp(self):
        self.wallet = get_or_create_wallet(self.tenant, self.student)
        credit_wallet(
            tenant=self.tenant,
            wallet=self.wallet,
            amount=Decimal("100.00"),
            idempotency_key="rec-init-credit",
            reference_id="rec-init",
            description="Init credit",
        )
        lock_package_funds(
            self.wallet,
            Decimal("90.00"),
            idempotency_key="rec-init-lock",
            description="Lock 90",
        )
        self.pkg = StudentPackage.objects.create(
            tenant=self.tenant,
            student=self.student,
            teacher=self.teacher,
            source_offer=self.offer,
            title=self.offer.title,
            duration_minutes=50,
            total_credits=5,
            total_paid=Decimal("90.00"),
            regular_unit_price_snapshot=Decimal("20.00"),
        )

    def test_clean_cross_table_reconciliation_passes(self):
        expected = compute_expected_balances(self.wallet)
        self.assertEqual(expected.expected_settled, Decimal("100.00"))
        self.assertEqual(expected.expected_reserved, Decimal("0.00"))
        self.assertEqual(expected.expected_package, Decimal("90.00"))

        audit_res = audit_wallet(wallet=self.wallet)
        self.assertFalse(audit_res["has_discrepancy"])
        self.assertEqual(audit_res["expected_package"], Decimal("90.00"))
        self.assertEqual(audit_res["package_discrepancy"], Decimal("0.00"))
        self.assertEqual(audit_res["contract_package_total"], Decimal("90.00"))
        self.assertEqual(audit_res["package_contract_discrepancy"], Decimal("0.00"))
        self.assertEqual(audit_res["package_booking_discrepancies"], [])

        self.assertEqual(reconcile_wallet_balances(tenant=self.tenant), [])

        out = StringIO()
        call_command("reconcile_wallet_balances", tenant_id=self.tenant.id, stdout=out)
        self.assertIn("passed", out.getvalue().lower())

    def test_detects_and_repairs_wallet_package_balance_drift(self):
        Wallet.objects.filter(pk=self.wallet.pk).update(
            package_balance=Decimal("45.00")
        )
        self.wallet.refresh_from_db()

        audit_res = audit_wallet(wallet=self.wallet)
        self.assertTrue(audit_res["has_discrepancy"])
        self.assertEqual(audit_res["package_discrepancy"], Decimal("-45.00"))

        with self.assertRaises(CommandError):
            call_command(
                "reconcile_wallet_balances",
                tenant_id=self.tenant.id,
                stdout=StringIO(),
            )

        dry = repair_wallet_cache(wallet_id=self.wallet.id, commit=False)
        self.assertTrue(dry["has_discrepancy"])
        self.assertEqual(dry["package_before"], Decimal("45.00"))
        self.assertEqual(dry["package_after"], Decimal("45.00"))

        repaired = repair_wallet_cache(wallet_id=self.wallet.id, commit=True)
        self.assertEqual(repaired["package_after"], Decimal("90.00"))
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.package_balance, Decimal("90.00"))

    def test_detects_wallet_to_student_package_contract_mismatch(self):
        # Mutate StudentPackage.recognized_amount without touching Wallet/Ledger
        StudentPackage.objects.filter(pk=self.pkg.pk).update(
            recognized_amount=Decimal("18.00"),
            used_credits=1,
        )
        audit_res = audit_wallet(wallet=self.wallet)
        self.assertTrue(audit_res["has_discrepancy"])
        self.assertEqual(audit_res["package_discrepancy"], Decimal("0.00"))
        self.assertEqual(audit_res["contract_package_total"], Decimal("72.00"))
        self.assertEqual(audit_res["package_contract_discrepancy"], Decimal("18.00"))

    def test_detects_student_package_to_booking_reserved_mismatch(self):
        start_at = timezone.now() + timedelta(days=3)
        Booking.objects.create(
            student=self.student,
            teacher=self.teacher,
            student_package=self.pkg,
            start_at=start_at,
            end_at=start_at + timedelta(minutes=50),
            duration_minutes=50,
            price=Decimal("18.00"),
            payment_status=Booking.PaymentStatus.RESERVED,
            held_amount=Decimal("18.00"),
        )
        # StudentPackage still has reserved_credits=0, reserved_amount=0.00
        audit_res = audit_wallet(wallet=self.wallet)
        self.assertTrue(audit_res["has_discrepancy"])
        self.assertEqual(len(audit_res["package_booking_discrepancies"]), 1)
        mismatch = audit_res["package_booking_discrepancies"][0]
        self.assertEqual(mismatch["package_id"], self.pkg.id)
        self.assertEqual(mismatch["expected_reserved_credits"], 1)
        self.assertEqual(mismatch["expected_reserved_amount"], Decimal("18.00"))

        # Once StudentPackage counters match, discrepancy clears
        StudentPackage.objects.filter(pk=self.pkg.pk).update(
            reserved_credits=1,
            reserved_amount=Decimal("18.00"),
        )
        self.assertFalse(audit_wallet(wallet=self.wallet)["has_discrepancy"])
