import logging
import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, NamedTuple
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, DecimalField, F, Sum, Value, When
from django.utils import timezone

from notifications.services import schedule_wallet_balance_updated
from payments.txhash import extract_txhash_from_reference, format_short_txhash
from wallet.exceptions import (
    CurrencyMismatchError,
    InsufficientBalanceError,
    InvalidAmountError,
    InvalidEntryTypeError,
    TenantMismatchError,
    WalletFrozenError,
)
from wallet.models import LedgerEntry, Wallet

if TYPE_CHECKING:
    from accounts.models import Tenant, User
    from booking.models import Booking

logger = logging.getLogger(__name__)

ALLOWED_CREDIT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.CREDIT,
        LedgerEntry.EntryType.WAIVER,
        LedgerEntry.EntryType.ADJUSTMENT_CREDIT,
    }
)

SETTLED_INCREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.CREDIT,
        LedgerEntry.EntryType.WAIVER,
        LedgerEntry.EntryType.ADJUSTMENT_CREDIT,
        LedgerEntry.EntryType.PACKAGE_WAIVER,
    }
)

SETTLED_DECREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.CONSUME,
        LedgerEntry.EntryType.PAYOUT_SETTLE,
        LedgerEntry.EntryType.ADJUSTMENT_DEBIT,
        LedgerEntry.EntryType.PACKAGE_CONSUME,
        LedgerEntry.EntryType.PACKAGE_CLAWBACK,
        LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
    }
)

RESERVED_INCREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.RESERVE,
        LedgerEntry.EntryType.PAYOUT_HOLD,
    }
)

RESERVED_DECREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.RELEASE,
        LedgerEntry.EntryType.CONSUME,
        LedgerEntry.EntryType.PAYOUT_SETTLE,
        LedgerEntry.EntryType.PAYOUT_RELEASE,
    }
)

PACKAGE_INCREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.PACKAGE_LOCK,
        LedgerEntry.EntryType.PACKAGE_WAIVER,
    }
)

PACKAGE_DECREMENT_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.PACKAGE_CONSUME,
        LedgerEntry.EntryType.PACKAGE_CLAWBACK,
        LedgerEntry.EntryType.PACKAGE_RELEASE,
        LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
    }
)

ALLOWED_PACKAGE_CONSUME_ENTRY_TYPES = frozenset(
    {
        LedgerEntry.EntryType.PACKAGE_CONSUME,
        LedgerEntry.EntryType.PACKAGE_CLAWBACK,
        LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT,
    }
)

STUDENT_LEDGER_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("CREDIT", "Credit"),
    ("HOLD", "Hold"),
    ("RELEASE", "Release"),
    ("SETTLEMENT", "Settlement"),
    ("REFUND", "Refund"),
    ("PACKAGE", "Package"),
)


class _EntryClassification(NamedTuple):
    category: str
    impact_direction: str
    impact_note: str


_STUDENT_ENTRY_CLASSIFICATION: dict[str, _EntryClassification] = {
    LedgerEntry.EntryType.CREDIT: _EntryClassification(
        "CREDIT", "positive", "Added to balance"
    ),
    LedgerEntry.EntryType.WAIVER: _EntryClassification(
        "CREDIT", "positive", "Penalty waiver credit"
    ),
    LedgerEntry.EntryType.ADJUSTMENT_CREDIT: _EntryClassification(
        "CREDIT", "positive", "Balance adjustment"
    ),
    LedgerEntry.EntryType.RESERVE: _EntryClassification(
        "HOLD", "negative", "Reserved for lesson"
    ),
    LedgerEntry.EntryType.RELEASE: _EntryClassification(
        "RELEASE", "positive", "Released from hold"
    ),
    LedgerEntry.EntryType.CONSUME: _EntryClassification(
        "SETTLEMENT", "neutral", "Paid from held funds"
    ),
    LedgerEntry.EntryType.ADJUSTMENT_DEBIT: _EntryClassification(
        "SETTLEMENT", "negative", "Balance adjustment"
    ),
    LedgerEntry.EntryType.PAYOUT_HOLD: _EntryClassification(
        "REFUND", "negative", "Reserved for refund"
    ),
    LedgerEntry.EntryType.PAYOUT_RELEASE: _EntryClassification(
        "REFUND", "positive", "Refund hold released"
    ),
    LedgerEntry.EntryType.PAYOUT_SETTLE: _EntryClassification(
        "REFUND", "neutral", "Refund sent from hold"
    ),
    LedgerEntry.EntryType.PACKAGE_LOCK: _EntryClassification(
        "PACKAGE", "negative", "Locked for lesson package"
    ),
    LedgerEntry.EntryType.PACKAGE_CONSUME: _EntryClassification(
        "PACKAGE", "neutral", "Used package credit"
    ),
    LedgerEntry.EntryType.PACKAGE_CLAWBACK: _EntryClassification(
        "PACKAGE", "neutral", "Package discount clawback"
    ),
    LedgerEntry.EntryType.PACKAGE_RELEASE: _EntryClassification(
        "PACKAGE", "positive", "Released from package"
    ),
    LedgerEntry.EntryType.PACKAGE_WAIVER: _EntryClassification(
        "PACKAGE", "neutral", "Package penalty waiver"
    ),
    LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT: _EntryClassification(
        "PACKAGE", "neutral", "Expired package settled"
    ),
}

_STUDENT_CATEGORY_ENTRY_TYPES: dict[str, tuple[str, ...]] = {
    cat_code: tuple(
        entry_type
        for entry_type, spec in _STUDENT_ENTRY_CLASSIFICATION.items()
        if spec.category == cat_code
    )
    for cat_code, _ in STUDENT_LEDGER_CATEGORIES
}

_CATEGORY_LABELS = dict(STUDENT_LEDGER_CATEGORIES)


class StudentLedgerEntryDisplay(NamedTuple):
    category: str
    category_label: str
    impact_direction: str
    formatted_impact: str
    impact_note: str


def classify_student_ledger_entry(
    *,
    entry_type: str,
    amount: Decimal,
) -> StudentLedgerEntryDisplay:
    """
    Map a LedgerEntry.EntryType and amount to a student-facing category and signed
    available-balance net impact without double-counting holds and settlements.
    """
    spec = _STUDENT_ENTRY_CLASSIFICATION.get(
        entry_type,
        _EntryClassification("SETTLEMENT", "neutral", ""),
    )
    abs_amount = abs(amount).quantize(Decimal("0.01"))
    if spec.impact_direction == "positive":
        formatted = f"+${abs_amount:.2f}"
    elif spec.impact_direction == "negative":
        formatted = f"-${abs_amount:.2f}"
    else:
        formatted = f"${abs_amount:.2f}"

    return StudentLedgerEntryDisplay(
        category=spec.category,
        category_label=_CATEGORY_LABELS.get(spec.category, spec.category.title()),
        impact_direction=spec.impact_direction,
        formatted_impact=formatted,
        impact_note=spec.impact_note,
    )


def get_entry_types_for_student_category(
    category: str | None,
) -> tuple[str, ...] | None:
    """Return underlying LedgerEntry.EntryType values for a student category, or None if invalid."""
    if not category:
        return None
    return _STUDENT_CATEGORY_ENTRY_TYPES.get(category.strip().upper())


_TENANT_MANUAL_PREFIX_RE = re.compile(r"tenant_\d+:manual_")
_CRYPTO_DEPOSIT_DESC_RE = re.compile(r"^BEP-20 USDT deposit:\s*(.+)$", re.IGNORECASE)
_BOOKING_REF_RE = re.compile(r"^booking_(\d+)$")
_BOOKING_DESC_RE = re.compile(r"booking\s*#(\d+)", re.IGNORECASE)
_INTERNAL_AUDIT_TOKEN_RE = re.compile(
    r"(tenant_\d+:manual_|manual top-up:|by (?:user:\d+|system)|\(\s*(?:consume|release):)",
    re.IGNORECASE,
)

_BOOKING_DESCRIPTION_TEMPLATES: dict[str, str] = {
    LedgerEntry.EntryType.RESERVE: "Lesson Hold",
    LedgerEntry.EntryType.RELEASE: "Lesson Hold Released",
    LedgerEntry.EntryType.CONSUME: "Lesson Settlement",
    LedgerEntry.EntryType.WAIVER: "Penalty Waiver Credit",
    LedgerEntry.EntryType.PACKAGE_CONSUME: "Package Lesson Settlement",
    LedgerEntry.EntryType.PACKAGE_WAIVER: "Package Penalty Waiver",
}

_STATIC_STUDENT_DESCRIPTIONS: dict[str, str] = {
    LedgerEntry.EntryType.ADJUSTMENT_CREDIT: "Account Balance Adjustment",
    LedgerEntry.EntryType.ADJUSTMENT_DEBIT: "Account Balance Adjustment",
    LedgerEntry.EntryType.PAYOUT_HOLD: "Refund Request Hold",
    LedgerEntry.EntryType.PAYOUT_RELEASE: "Refund Hold Released",
    LedgerEntry.EntryType.PAYOUT_SETTLE: "Refund Completed",
    LedgerEntry.EntryType.PACKAGE_LOCK: "Lesson Package Purchase",
    LedgerEntry.EntryType.PACKAGE_CLAWBACK: "Package Discount Clawback",
    LedgerEntry.EntryType.PACKAGE_RELEASE: "Package Cancellation Release",
    LedgerEntry.EntryType.PACKAGE_EXPIRE_FORFEIT: "Expired Package Settlement",
}


def _extract_booking_id(entry: LedgerEntry) -> str | None:
    ref_match = _BOOKING_REF_RE.match((entry.reference_id or "").strip())
    if ref_match:
        return ref_match.group(1)
    desc_match = _BOOKING_DESC_RE.search(entry.description or "")
    if desc_match:
        return desc_match.group(1)
    return None


def format_student_ledger_description(entry: LedgerEntry) -> str:
    """
    Return a student-safe, human-readable description for a LedgerEntry without
    exposing internal audit tokens (actor IDs, settlement codes, or tenant prefixes).
    """
    entry_type = entry.entry_type
    raw_desc = (entry.description or "").strip()

    if entry_type in _STATIC_STUDENT_DESCRIPTIONS:
        return _STATIC_STUDENT_DESCRIPTIONS[entry_type]

    if entry_type in _BOOKING_DESCRIPTION_TEMPLATES:
        base_label = _BOOKING_DESCRIPTION_TEMPLATES[entry_type]
        booking_id = _extract_booking_id(entry)
        label = f"{base_label} for Booking #{booking_id}" if booking_id else base_label
        if (
            entry_type
            in (
                LedgerEntry.EntryType.CONSUME,
                LedgerEntry.EntryType.RELEASE,
            )
            and "DISPUTE_" in raw_desc
        ):
            return f"{label} (Dispute Resolved)"
        return label

    if entry_type == LedgerEntry.EntryType.CREDIT:
        if _CRYPTO_DEPOSIT_DESC_RE.match(raw_desc) or (
            entry.reference_id or ""
        ).startswith("bsc_usdt:"):
            txhash = extract_txhash_from_reference(
                raw_desc
            ) or extract_txhash_from_reference(entry.reference_id or "")
            if txhash:
                return f"Wallet Deposit (BEP-20 USDT) ({format_short_txhash(txhash)})"
            return "Wallet Deposit (BEP-20 USDT)"
        if not raw_desc or _INTERNAL_AUDIT_TOKEN_RE.search(raw_desc):
            return "Wallet Deposit Credit"
        return raw_desc

    return _TENANT_MANUAL_PREFIX_RE.sub("", raw_desc) or "Wallet Transaction"


def attach_student_ledger_display_fields(
    entries: list[LedgerEntry],
    viewer_tz: ZoneInfo,
) -> None:
    """
    Attach localized timestamps, 5-category badge metadata, signed available-balance
    net impact, and post-entry available balance snapshot for student ledger rendering.
    """
    for entry in entries:
        local_dt: datetime | None = (
            timezone.localtime(entry.created_at, viewer_tz).replace(tzinfo=None)
            if entry.created_at is not None
            else None
        )
        entry.local_created_at = local_dt
        entry.student_display = classify_student_ledger_entry(
            entry_type=entry.entry_type,
            amount=entry.amount,
        )
        entry.available_after = (
            entry.settled_after - entry.reserved_after - entry.package_after
        ).quantize(Decimal("0.01"))
        entry.student_description = format_student_ledger_description(entry)


class StudentWalletSnapshot(NamedTuple):
    tenant: "Tenant | None"
    wallet: Wallet | None
    available_balance: Decimal
    reserved_balance: Decimal
    settled_balance: Decimal
    currency: str
    is_frozen: bool
    package_balance: Decimal = Decimal("0.00")


def get_student_wallet_snapshot(
    user: "User",
    *,
    request=None,
) -> StudentWalletSnapshot:
    """
    Read-only lookup of a student's wallet balances for the active storefront tenant.
    Caches on request (when provided) to avoid duplicate queries between view and context processor.
    Returns zero balances without creating a Wallet row when none exists.
    """
    if request is not None:
        cached = getattr(request, "_student_wallet_snapshot", None)
        if cached is not None:
            return cached

    from accounts.legal import get_default_tenant

    tenant = get_default_tenant()
    wallet = None
    if tenant is not None:
        wallet = Wallet.objects.filter(
            tenant=tenant,
            user=user,
            currency=tenant.default_currency,
        ).first()

    if wallet is None:
        snapshot = StudentWalletSnapshot(
            tenant=tenant,
            wallet=None,
            available_balance=Decimal("0.00"),
            reserved_balance=Decimal("0.00"),
            settled_balance=Decimal("0.00"),
            currency=tenant.default_currency if tenant is not None else "USD",
            is_frozen=False,
            package_balance=Decimal("0.00"),
        )
    else:
        snapshot = StudentWalletSnapshot(
            tenant=tenant,
            wallet=wallet,
            available_balance=wallet.available_balance,
            reserved_balance=wallet.reserved_balance,
            settled_balance=wallet.settled_balance,
            currency=wallet.currency,
            is_frozen=wallet.is_frozen,
            package_balance=wallet.package_balance,
        )

    if request is not None:
        request._student_wallet_snapshot = snapshot
    return snapshot


class ExpectedBalances(NamedTuple):
    expected_settled: Decimal
    expected_reserved: Decimal
    expected_package: Decimal = Decimal("0.00")


def compute_expected_balances(wallet: Wallet) -> ExpectedBalances:
    """
    Computes expected settled, reserved, and package balances directly from the wallet's
    immutable LedgerEntries. Uses database-level conditional aggregation for speed and precision.
    """
    aggregates = wallet.entries.aggregate(
        settled_inc=Sum(
            Case(
                When(entry_type__in=SETTLED_INCREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
        settled_dec=Sum(
            Case(
                When(entry_type__in=SETTLED_DECREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
        reserved_inc=Sum(
            Case(
                When(entry_type__in=RESERVED_INCREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
        reserved_dec=Sum(
            Case(
                When(entry_type__in=RESERVED_DECREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
        package_inc=Sum(
            Case(
                When(entry_type__in=PACKAGE_INCREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
        package_dec=Sum(
            Case(
                When(entry_type__in=PACKAGE_DECREMENT_ENTRY_TYPES, then=F("amount")),
                default=Value(Decimal("0.00")),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )
        ),
    )

    settled = (aggregates["settled_inc"] or Decimal("0.00")) - (
        aggregates["settled_dec"] or Decimal("0.00")
    )
    reserved = (aggregates["reserved_inc"] or Decimal("0.00")) - (
        aggregates["reserved_dec"] or Decimal("0.00")
    )
    package = (aggregates["package_inc"] or Decimal("0.00")) - (
        aggregates["package_dec"] or Decimal("0.00")
    )

    return ExpectedBalances(
        expected_settled=settled.quantize(Decimal("0.01")),
        expected_reserved=reserved.quantize(Decimal("0.01")),
        expected_package=package.quantize(Decimal("0.01")),
    )


def _audit_package_contracts(wallet: Wallet) -> tuple[Decimal, Decimal, list[dict]]:
    from booking.models import Booking
    from packages.models import StudentPackage

    packages = list(
        StudentPackage.objects.filter(
            tenant_id=wallet.tenant_id,
            student_id=wallet.user_id,
        )
    )
    contract_package_total = sum(
        (pkg.remaining_value for pkg in packages),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    package_contract_discrepancy = (
        wallet.package_balance - contract_package_total
    ).quantize(Decimal("0.01"))

    booking_discrepancies: list[dict] = []
    if packages:
        reserved_rows = (
            Booking.objects.filter(
                student_package_id__in=[pkg.id for pkg in packages],
                payment_status=Booking.PaymentStatus.RESERVED,
            )
            .values("student_package_id")
            .annotate(
                reserved_count=Count("id"),
                reserved_sum=Sum("held_amount"),
            )
        )
        reserved_by_pkg = {row["student_package_id"]: row for row in reserved_rows}
        for pkg in packages:
            row = reserved_by_pkg.get(pkg.id)
            expected_credits = int(row["reserved_count"]) if row else 0
            expected_amount = (
                (row["reserved_sum"] or Decimal("0.00")).quantize(Decimal("0.01"))
                if row
                else Decimal("0.00")
            )
            if (
                pkg.reserved_credits != expected_credits
                or pkg.reserved_amount != expected_amount
            ):
                booking_discrepancies.append(
                    {
                        "package_id": pkg.id,
                        "cached_reserved_credits": pkg.reserved_credits,
                        "expected_reserved_credits": expected_credits,
                        "cached_reserved_amount": pkg.reserved_amount,
                        "expected_reserved_amount": expected_amount,
                    }
                )

    return contract_package_total, package_contract_discrepancy, booking_discrepancies


def audit_wallet(*, wallet: Wallet) -> dict:
    """
    Audits a single wallet's cached balance against its immutable ledger entries
    and cross-checks package contracts and reserved package bookings.
    """
    breakdown = compute_expected_balances(wallet)
    settled_diff = (wallet.settled_balance - breakdown.expected_settled).quantize(
        Decimal("0.01")
    )
    reserved_diff = (wallet.reserved_balance - breakdown.expected_reserved).quantize(
        Decimal("0.01")
    )
    package_diff = (wallet.package_balance - breakdown.expected_package).quantize(
        Decimal("0.01")
    )
    (
        contract_package_total,
        package_contract_discrepancy,
        package_booking_discrepancies,
    ) = _audit_package_contracts(wallet)

    has_discrepancy = (
        (settled_diff != Decimal("0.00"))
        or (reserved_diff != Decimal("0.00"))
        or (package_diff != Decimal("0.00"))
        or (package_contract_discrepancy != Decimal("0.00"))
        or bool(package_booking_discrepancies)
    )

    return {
        "wallet_id": wallet.id,
        "user_id": wallet.user_id,
        "tenant_id": wallet.tenant_id,
        "currency": wallet.currency,
        "is_frozen": wallet.is_frozen,
        "cached_settled": wallet.settled_balance,
        "expected_settled": breakdown.expected_settled,
        "cached_reserved": wallet.reserved_balance,
        "expected_reserved": breakdown.expected_reserved,
        "cached_package": wallet.package_balance,
        "expected_package": breakdown.expected_package,
        "settled_discrepancy": settled_diff,
        "reserved_discrepancy": reserved_diff,
        "package_discrepancy": package_diff,
        "contract_package_total": contract_package_total,
        "package_contract_discrepancy": package_contract_discrepancy,
        "package_booking_discrepancies": package_booking_discrepancies,
        "has_discrepancy": has_discrepancy,
    }


def reconcile_wallet_balances(*, tenant: "Tenant | None" = None) -> list[dict]:
    """
    Scans active wallets and computes discrepancies between cached snapshots, ledger entries,
    and StudentPackage / Booking contracts.
    Emits a CRITICAL log entry for any detected mismatch.
    Returns a list of audit discrepancy records.
    """
    wallets = Wallet.objects.filter(user__is_active=True).select_related(
        "user", "tenant"
    )
    if tenant is not None:
        wallets = wallets.filter(tenant=tenant)

    discrepancies: list[dict] = []
    for wallet in wallets:
        audit_res = audit_wallet(wallet=wallet)
        if audit_res["has_discrepancy"]:
            logger.critical(
                "Wallet balance discrepancy detected: wallet_id=%s tenant_id=%s user_id=%s "
                "cached_settled=%s expected_settled=%s cached_reserved=%s expected_reserved=%s "
                "cached_package=%s expected_package=%s contract_package=%s booking_mismatches=%s",
                wallet.id,
                wallet.tenant_id,
                wallet.user_id,
                audit_res["cached_settled"],
                audit_res["expected_settled"],
                audit_res["cached_reserved"],
                audit_res["expected_reserved"],
                audit_res["cached_package"],
                audit_res["expected_package"],
                audit_res["contract_package_total"],
                len(audit_res["package_booking_discrepancies"]),
            )
            discrepancies.append(audit_res)

    return discrepancies


def freeze_wallet(*, wallet_id: int, is_frozen: bool) -> Wallet:
    """
    Updates the is_frozen state of a wallet atomically under select_for_update lock.
    Emits a structured audit log and returns the updated Wallet instance.
    """
    with transaction.atomic():
        wallet = Wallet.objects.select_for_update().get(pk=wallet_id)
        wallet.is_frozen = is_frozen
        wallet.save(update_fields=["is_frozen", "updated_at"])

        logger.info(
            "Wallet frozen state updated: wallet_id=%s is_frozen=%s",
            wallet.id,
            is_frozen,
        )
        return wallet


def repair_wallet_cache(
    *,
    wallet_id: int,
    admin_user: "User | None" = None,
    commit: bool = False,
) -> dict:
    """
    Audits and optionally repairs a wallet's cached balance from its immutable ledger entries.
    When commit=True, updates the wallet snapshot under select_for_update row lock and emits an audit log.
    """
    with transaction.atomic():
        locked_wallet = Wallet.objects.select_for_update().get(pk=wallet_id)
        audit_res = audit_wallet(wallet=locked_wallet)

        old_settled = locked_wallet.settled_balance
        old_reserved = locked_wallet.reserved_balance
        old_package = locked_wallet.package_balance
        expected_settled = audit_res["expected_settled"]
        expected_reserved = audit_res["expected_reserved"]
        expected_package = audit_res["expected_package"]
        has_discrepancy = audit_res["has_discrepancy"]
        ledger_has_discrepancy = (
            (audit_res["settled_discrepancy"] != Decimal("0.00"))
            or (audit_res["reserved_discrepancy"] != Decimal("0.00"))
            or (audit_res["package_discrepancy"] != Decimal("0.00"))
        )

        if commit and ledger_has_discrepancy:
            locked_wallet.settled_balance = expected_settled
            locked_wallet.reserved_balance = expected_reserved
            locked_wallet.package_balance = expected_package
            locked_wallet.save(
                update_fields=[
                    "settled_balance",
                    "reserved_balance",
                    "package_balance",
                    "updated_at",
                ]
            )

            logger.info(
                "Wallet balance cache repaired: wallet_id=%s admin_id=%s "
                "settled_before=%s settled_after=%s reserved_before=%s reserved_after=%s "
                "package_before=%s package_after=%s",
                locked_wallet.id,
                admin_user.id if admin_user else None,
                old_settled,
                expected_settled,
                old_reserved,
                expected_reserved,
                old_package,
                expected_package,
            )

        return {
            "wallet_id": wallet_id,
            "admin_id": admin_user.id if admin_user else None,
            "committed": commit,
            "has_discrepancy": has_discrepancy,
            "settled_before": old_settled,
            "settled_after": (
                expected_settled if (commit and ledger_has_discrepancy) else old_settled
            ),
            "reserved_before": old_reserved,
            "reserved_after": (
                expected_reserved
                if (commit and ledger_has_discrepancy)
                else old_reserved
            ),
            "package_before": old_package,
            "package_after": (
                expected_package if (commit and ledger_has_discrepancy) else old_package
            ),
            "expected_settled": expected_settled,
            "expected_reserved": expected_reserved,
            "expected_package": expected_package,
            "contract_package_total": audit_res["contract_package_total"],
            "package_contract_discrepancy": audit_res["package_contract_discrepancy"],
            "package_booking_discrepancies": audit_res["package_booking_discrepancies"],
        }


def _validate_positive_decimal(amount: Decimal) -> None:
    if not isinstance(amount, Decimal) or amount <= Decimal("0.00"):
        raise InvalidAmountError(
            f"Amount must be a positive Decimal, got {amount!r} ({type(amount).__name__})"
        )


def _lock_wallet(tenant: "Tenant", wallet: Wallet) -> Wallet:
    try:
        return Wallet.objects.select_for_update().get(pk=wallet.pk, tenant=tenant)
    except Wallet.DoesNotExist:
        raise TenantMismatchError(
            f"Wallet {wallet.pk} does not belong to tenant {tenant.pk} or does not exist."
        )


def _sync_wallet_instance(wallet: Wallet, locked_wallet: Wallet) -> None:
    wallet.settled_balance = locked_wallet.settled_balance
    wallet.reserved_balance = locked_wallet.reserved_balance
    wallet.package_balance = locked_wallet.package_balance
    wallet.updated_at = locked_wallet.updated_at


def get_or_create_wallet(
    tenant: "Tenant",
    user: "User",
    currency: str = "USD",
) -> Wallet:
    """
    Idempotently retrieves or creates a Wallet for the given tenant, user, and currency.
    Safely handles concurrent creations via an inner savepoint and database constraint fallback.
    """
    try:
        with transaction.atomic():
            wallet, _ = Wallet.objects.get_or_create(
                tenant=tenant,
                user=user,
                currency=currency,
            )
            return wallet
    except IntegrityError:
        return Wallet.objects.get(
            tenant=tenant,
            user=user,
            currency=currency,
        )


def credit_wallet(
    *,
    tenant: "Tenant",
    wallet: Wallet,
    amount: Decimal,
    idempotency_key: str,
    reference_id: str,
    description: str,
    entry_type: str = LedgerEntry.EntryType.CREDIT,
    emit_ws_event: bool = True,
) -> LedgerEntry:
    """
    Credits a wallet's settled_balance atomically under select_for_update lock.
    Creates an immutable LedgerEntry audit record and pushes a live balance update
    to the wallet owner's private Channels group upon transaction commit when emit_ws_event=True.
    Allowed even if wallet.is_frozen is True.
    """
    _validate_positive_decimal(amount)

    if entry_type not in ALLOWED_CREDIT_ENTRY_TYPES:
        raise InvalidEntryTypeError(
            f"Entry type {entry_type!r} is not allowed for credit_wallet. "
            f"Allowed: {sorted(ALLOWED_CREDIT_ENTRY_TYPES)}"
        )

    with transaction.atomic():
        locked_wallet = _lock_wallet(tenant, wallet)

        locked_wallet.settled_balance += amount
        locked_wallet.save(update_fields=["settled_balance", "updated_at"])

        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=entry_type,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=idempotency_key,
            reference_id=reference_id,
            description=description,
        )

        if emit_ws_event:
            schedule_wallet_balance_updated(
                locked_wallet,
                entry_id=entry.id,
                entry_type=entry_type,
                amount=amount,
            )

        _sync_wallet_instance(wallet, locked_wallet)
        return entry


def reserve_funds(
    *,
    tenant: "Tenant",
    wallet: Wallet,
    amount: Decimal,
    idempotency_key: str,
    reference_id: str,
    description: str,
) -> LedgerEntry:
    """
    Reserves funds from a wallet's available_balance atomically under select_for_update lock.
    Increments reserved_balance and creates an immutable RESERVE LedgerEntry.
    Rejects if wallet is frozen or available_balance is insufficient.
    """
    _validate_positive_decimal(amount)

    with transaction.atomic():
        locked_wallet = _lock_wallet(tenant, wallet)

        if locked_wallet.is_frozen:
            raise WalletFrozenError(
                f"Wallet {locked_wallet.pk} is frozen; cannot reserve funds."
            )

        if locked_wallet.available_balance < amount:
            raise InsufficientBalanceError(
                f"Insufficient available balance: required {amount}, "
                f"available {locked_wallet.available_balance}."
            )

        locked_wallet.reserved_balance += amount
        locked_wallet.save(update_fields=["reserved_balance", "updated_at"])

        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=LedgerEntry.EntryType.RESERVE,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=idempotency_key,
            reference_id=reference_id,
            description=description,
        )

        _sync_wallet_instance(wallet, locked_wallet)
        return entry


def adjust_wallet(
    *,
    tenant: "Tenant",
    wallet: Wallet,
    amount: Decimal,
    direction: str,
    reason: str,
    admin_user: "User",
) -> LedgerEntry:
    """
    Executes an administrative balance adjustment (credit or debit) under select_for_update lock.
    Enforces strict direction, amount, reason, and tenant validations.
    Emits a structured security audit log and creates an immutable LedgerEntry.
    """
    if direction not in ("credit", "debit"):
        raise ValueError(
            f"Invalid direction {direction!r}. Must be 'credit' or 'debit'."
        )

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Reason must be a non-empty string.")

    _validate_positive_decimal(amount)

    if wallet.tenant_id != tenant.id:
        raise TenantMismatchError(
            f"Wallet {wallet.pk} does not belong to tenant {tenant.pk}."
        )

    with transaction.atomic():
        locked_wallet = _lock_wallet(tenant, wallet)

        if direction == "credit":
            locked_wallet.settled_balance += amount
            entry_type = LedgerEntry.EntryType.ADJUSTMENT_CREDIT
        else:  # direction == "debit"
            if locked_wallet.available_balance < amount:
                raise InsufficientBalanceError(
                    f"Insufficient available balance: required {amount}, "
                    f"available {locked_wallet.available_balance}."
                )
            locked_wallet.settled_balance -= amount
            entry_type = LedgerEntry.EntryType.ADJUSTMENT_DEBIT

        locked_wallet.save(update_fields=["settled_balance", "updated_at"])

        idempotency_key = (
            f"tenant_{tenant.id}:adjust_{locked_wallet.id}:{uuid.uuid4().hex}"
        )
        reference_id = f"admin_{admin_user.id}"
        description = f"Administrative adjustment ({direction}): {reason.strip()}"

        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=entry_type,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=idempotency_key,
            reference_id=reference_id,
            description=description,
        )

        if direction == "credit":
            schedule_wallet_balance_updated(
                locked_wallet,
                entry_id=entry.id,
                entry_type=entry_type,
                amount=amount,
            )

        _sync_wallet_instance(wallet, locked_wallet)

        logger.info(
            "Administrative wallet adjustment: wallet_id=%s admin_id=%s direction=%s amount=%s reason=%r entry_id=%s",
            locked_wallet.id,
            admin_user.id,
            direction,
            amount,
            reason.strip(),
            entry.id,
        )

        return entry


def _lock_booking_wallet(tenant: "Tenant", student_id: int) -> Wallet:
    locked_wallet = (
        Wallet.objects.select_for_update()
        .filter(
            tenant=tenant,
            user_id=student_id,
            currency=tenant.default_currency,
        )
        .first()
    )
    if locked_wallet is None:
        mismatched = Wallet.objects.filter(tenant=tenant, user_id=student_id).first()
        if mismatched is not None:
            raise CurrencyMismatchError(
                f"Wallet currency {mismatched.currency} does not match "
                f"tenant default currency {tenant.default_currency}."
            )
        raise Wallet.DoesNotExist(
            f"No wallet found for user {student_id} in tenant {tenant.pk}."
        )
    return locked_wallet


def _lock_tenant_booking(tenant: "Tenant", booking: "Booking"):
    from booking.models import Booking
    from portfolio.models import TeacherProfile

    locked_teacher = TeacherProfile.objects.select_for_update().get(
        pk=booking.teacher_id
    )
    if tenant.teacher_profile_id != locked_teacher.pk:
        raise TenantMismatchError(
            f"Booking {booking.pk} does not belong to tenant {tenant.pk}."
        )
    locked_booking = Booking.objects.select_for_update().get(pk=booking.pk)
    return locked_teacher, locked_booking


def settle_booking(
    *,
    tenant: "Tenant",
    booking: "Booking",
    action: str,
    actor: "User | None" = None,
    reason: str,
    now: datetime | None = None,
) -> LedgerEntry | None:
    """
    Executes the terminal financial settlement of a booking hold under strict lock ordering:
    TeacherProfile -> Booking -> Wallet (-> StudentPackage when package-funded).

    Returns None idempotently if the booking's payment_status is not RESERVED after locking.
    Permits settling existing holds even when the student's wallet is frozen.
    """
    from booking.models import Booking
    from packages.models import StudentPackage

    if action not in ("consume", "release"):
        raise ValueError(
            f"Invalid settlement action {action!r}. Must be 'consume' or 'release'."
        )

    if reason not in Booking.SettlementReason.values:
        raise ValueError(
            f"Invalid settlement reason {reason!r}. Must be a valid Booking.SettlementReason."
        )

    current_time = now or timezone.now()

    with transaction.atomic():
        _, locked_booking = _lock_tenant_booking(tenant, booking)
        if locked_booking.payment_status != Booking.PaymentStatus.RESERVED:
            booking.payment_status = locked_booking.payment_status
            booking.settlement_reason = locked_booking.settlement_reason
            return None

        amount = locked_booking.held_amount
        locked_wallet = _lock_booking_wallet(tenant, locked_booking.student_id)
        actor_label = f"user:{actor.id}" if actor is not None else "system"

        if locked_booking.student_package_id is not None:
            locked_pkg = StudentPackage.objects.select_for_update().get(
                pk=locked_booking.student_package_id
            )
            if locked_pkg.reserved_credits < 1 or locked_pkg.reserved_amount < amount:
                raise InsufficientBalanceError(
                    f"Insufficient package credit hold to settle {amount}: "
                    f"reserved_credits={locked_pkg.reserved_credits}, "
                    f"reserved_amount={locked_pkg.reserved_amount}."
                )

            locked_pkg.reserved_credits -= 1
            locked_pkg.reserved_amount = (locked_pkg.reserved_amount - amount).quantize(
                Decimal("0.01")
            )

            if action == "release":
                if (
                    locked_pkg.expires_at is not None
                    and current_time >= locked_pkg.expires_at
                    and locked_pkg.forfeited_at is None
                ):
                    grace_days = int(
                        getattr(settings, "PACKAGE_POST_EXPIRY_GRACE_DAYS", 7)
                    )
                    grace_deadline = current_time + timedelta(days=grace_days)
                    if reason == Booking.SettlementReason.STUDENT_CANCELLED:
                        if not locked_pkg.student_grace_used:
                            locked_pkg.student_grace_used = True
                            locked_pkg.grace_expires_at = (
                                max(locked_pkg.grace_expires_at, grace_deadline)
                                if locked_pkg.grace_expires_at
                                else grace_deadline
                            )
                            locked_pkg.status = StudentPackage.Status.ACTIVE
                        elif (
                            locked_pkg.grace_expires_at is not None
                            and current_time < locked_pkg.grace_expires_at
                        ):
                            locked_pkg.status = StudentPackage.Status.ACTIVE
                        else:
                            locked_pkg.status = StudentPackage.Status.EXPIRED
                    else:
                        locked_pkg.grace_expires_at = (
                            max(locked_pkg.grace_expires_at, grace_deadline)
                            if locked_pkg.grace_expires_at
                            else grace_deadline
                        )
                        locked_pkg.status = StudentPackage.Status.ACTIVE

                locked_pkg.save(
                    update_fields=[
                        "reserved_credits",
                        "reserved_amount",
                        "student_grace_used",
                        "grace_expires_at",
                        "status",
                        "updated_at",
                    ]
                )
                locked_booking.payment_status = Booking.PaymentStatus.RELEASED
                locked_booking.settlement_reason = reason
                locked_booking.save(
                    update_fields=["payment_status", "settlement_reason", "updated_at"]
                )
                booking.payment_status = locked_booking.payment_status
                booking.settlement_reason = locked_booking.settlement_reason
                booking.updated_at = locked_booking.updated_at
                return None

            locked_pkg.used_credits += 1
            locked_pkg.recognized_amount = (
                locked_pkg.recognized_amount + amount
            ).quantize(Decimal("0.01"))
            if (
                locked_pkg.used_credits == locked_pkg.total_credits
                and locked_pkg.reserved_credits == 0
            ):
                locked_pkg.status = StudentPackage.Status.EXHAUSTED
            locked_pkg.save(
                update_fields=[
                    "reserved_credits",
                    "reserved_amount",
                    "used_credits",
                    "recognized_amount",
                    "status",
                    "updated_at",
                ]
            )
            locked_booking.payment_status = Booking.PaymentStatus.CONSUMED
            locked_booking.settlement_reason = reason
            locked_booking.save(
                update_fields=["payment_status", "settlement_reason", "updated_at"]
            )

            entry = None
            if amount > Decimal("0.00"):
                entry = consume_package_funds(
                    locked_wallet,
                    amount,
                    idempotency_key=f"tenant:{tenant.id}:booking:{locked_booking.id}:settle",
                    description=(
                        f"Package booking settlement ({action}: {reason}) by {actor_label} "
                        f"for booking #{locked_booking.id}"
                    ),
                    entry_type=LedgerEntry.EntryType.PACKAGE_CONSUME,
                    booking=locked_booking,
                    emit_ws_event=False,
                )

            booking.payment_status = locked_booking.payment_status
            booking.settlement_reason = locked_booking.settlement_reason
            booking.updated_at = locked_booking.updated_at
            return entry

        _validate_positive_decimal(amount)

        if action == "release":
            if locked_wallet.reserved_balance < amount:
                raise InsufficientBalanceError(
                    f"Insufficient reserved balance to release {amount}: "
                    f"reserved={locked_wallet.reserved_balance}."
                )
            locked_wallet.reserved_balance -= amount
            locked_wallet.save(update_fields=["reserved_balance", "updated_at"])
            entry_type = LedgerEntry.EntryType.RELEASE
            new_payment_status = Booking.PaymentStatus.RELEASED
        else:
            if (
                locked_wallet.reserved_balance < amount
                or locked_wallet.settled_balance < amount
            ):
                raise InsufficientBalanceError(
                    f"Insufficient balance to consume {amount}: "
                    f"settled={locked_wallet.settled_balance}, "
                    f"reserved={locked_wallet.reserved_balance}."
                )
            locked_wallet.settled_balance -= amount
            locked_wallet.reserved_balance -= amount
            locked_wallet.save(
                update_fields=["settled_balance", "reserved_balance", "updated_at"]
            )
            entry_type = LedgerEntry.EntryType.CONSUME
            new_payment_status = Booking.PaymentStatus.CONSUMED

        locked_booking.payment_status = new_payment_status
        locked_booking.settlement_reason = reason
        locked_booking.save(
            update_fields=["payment_status", "settlement_reason", "updated_at"]
        )

        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=entry_type,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=f"tenant:{tenant.id}:booking:{locked_booking.id}:settle",
            reference_id=f"booking_{locked_booking.id}",
            description=(
                f"Booking settlement ({action}: {reason}) by {actor_label} "
                f"for booking #{locked_booking.id}"
            ),
        )

        booking.payment_status = locked_booking.payment_status
        booking.settlement_reason = locked_booking.settlement_reason
        booking.updated_at = locked_booking.updated_at
        return entry


def waive_penalty(
    *,
    tenant: "Tenant",
    booking: "Booking",
    teacher_user: "User",
    reason: str = "Goodwill fee waiver",
    now: datetime | None = None,
) -> LedgerEntry:
    """
    Issues a single-use compensatory WAIVER (or PACKAGE_WAIVER) ledger entry restoring
    a consumed late-cancellation or student-absence fee under
    TeacherProfile -> Booking -> Wallet (-> StudentPackage) locks.
    """
    from booking.models import Booking
    from packages.models import StudentPackage

    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("Waiver reason must be a non-empty string.")

    waivable_reasons = (
        Booking.SettlementReason.LATE_CANCEL,
        Booking.SettlementReason.STUDENT_ABSENT,
    )
    current_time = now or timezone.now()

    with transaction.atomic():
        locked_teacher, locked_booking = _lock_tenant_booking(tenant, booking)

        if locked_teacher.user_id != teacher_user.id:
            raise ValidationError(
                f"User {teacher_user.id} is not authorized to waive penalties for tenant {tenant.pk}."
            )

        if (
            locked_booking.settlement_reason not in waivable_reasons
            or locked_booking.payment_status != Booking.PaymentStatus.CONSUMED
        ):
            raise ValidationError(
                "Penalty waiver is only permitted for consumed LATE_CANCEL or STUDENT_ABSENT bookings."
            )

        amount = locked_booking.held_amount
        _validate_positive_decimal(amount)

        locked_wallet = _lock_booking_wallet(tenant, locked_booking.student_id)

        if locked_booking.student_package_id is not None:
            locked_pkg = StudentPackage.objects.select_for_update().get(
                pk=locked_booking.student_package_id
            )
            if locked_pkg.status == StudentPackage.Status.CANCELLED_REFUNDED:
                raise ValidationError(
                    "Cannot waive a penalty for a cancelled and refunded package."
                )
            if locked_pkg.forfeited_at is not None:
                raise ValidationError("Cannot waive a penalty for a forfeited package.")
            if locked_pkg.used_credits < 1 or locked_pkg.recognized_amount < amount:
                raise InsufficientBalanceError(
                    "Package usage counters do not match the booking penalty to waive."
                )

            locked_pkg.used_credits -= 1
            locked_pkg.recognized_amount = (
                locked_pkg.recognized_amount - amount
            ).quantize(Decimal("0.01"))

            if locked_pkg.status == StudentPackage.Status.EXHAUSTED:
                locked_pkg.status = StudentPackage.Status.ACTIVE

            if (
                locked_pkg.expires_at is not None
                and current_time >= locked_pkg.expires_at
            ):
                grace_days = int(getattr(settings, "PACKAGE_POST_EXPIRY_GRACE_DAYS", 7))
                grace_deadline = current_time + timedelta(days=grace_days)
                locked_pkg.grace_expires_at = max(
                    locked_pkg.grace_expires_at or current_time,
                    grace_deadline,
                )
                locked_pkg.status = StudentPackage.Status.ACTIVE

            locked_pkg.save(
                update_fields=[
                    "used_credits",
                    "recognized_amount",
                    "status",
                    "grace_expires_at",
                    "updated_at",
                ]
            )

            description = (
                f"Package penalty waiver for booking #{locked_booking.id}: {reason.strip()}"
            )[:255]
            entry = waive_package_funds(
                locked_wallet,
                amount,
                idempotency_key=f"tenant:{tenant.id}:booking:{locked_booking.id}:waiver",
                description=description,
                booking=locked_booking,
                emit_ws_event=True,
            )

            logger.info(
                "Package penalty waived: tenant_id=%s booking_id=%s package_id=%s teacher_user_id=%s amount=%s entry_id=%s",
                tenant.id,
                locked_booking.id,
                locked_pkg.id,
                teacher_user.id,
                amount,
                entry.id,
            )
            return entry

        locked_wallet.settled_balance += amount
        locked_wallet.save(update_fields=["settled_balance", "updated_at"])

        description = (
            f"Penalty waiver for booking #{locked_booking.id}: {reason.strip()}"
        )[:255]
        entry = LedgerEntry.objects.create(
            tenant=tenant,
            wallet=locked_wallet,
            entry_type=LedgerEntry.EntryType.WAIVER,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=f"tenant:{tenant.id}:booking:{locked_booking.id}:waiver",
            reference_id=f"booking_{locked_booking.id}",
            description=description,
        )

        schedule_wallet_balance_updated(
            locked_wallet,
            entry_id=entry.id,
            entry_type=LedgerEntry.EntryType.WAIVER,
            amount=amount,
        )

        logger.info(
            "Penalty waived: tenant_id=%s booking_id=%s teacher_user_id=%s amount=%s entry_id=%s",
            tenant.id,
            locked_booking.id,
            teacher_user.id,
            amount,
            entry.id,
        )
        return entry


def _resolve_package_reference_id(
    *,
    booking: "Booking | None" = None,
    metadata: dict | None = None,
    idempotency_key: str,
) -> str:
    if booking is not None:
        return f"booking_{booking.id}"
    if metadata:
        if metadata.get("reference_id"):
            return str(metadata["reference_id"])[:128]
        if metadata.get("package_id") is not None:
            return f"package_{metadata['package_id']}"[:128]
    return idempotency_key[:128]


def _apply_package_wallet_mutation(
    *,
    wallet: Wallet,
    amount: Decimal,
    entry_type: str,
    settled_delta: Decimal,
    package_delta: Decimal,
    idempotency_key: str,
    description: str,
    booking: "Booking | None" = None,
    metadata: dict | None = None,
    emit_ws_event: bool = True,
    block_if_frozen: bool = False,
) -> LedgerEntry:
    """
    Shared atomic helper for package-balance wallet mutations under Wallet select_for_update lock.
    """
    _validate_positive_decimal(amount)

    with transaction.atomic():
        locked_wallet = _lock_wallet(wallet.tenant, wallet)

        if block_if_frozen and locked_wallet.is_frozen:
            raise WalletFrozenError(
                f"Wallet {locked_wallet.pk} is frozen; cannot lock package funds."
            )

        if package_delta > Decimal("0.00") and settled_delta == Decimal("0.00"):
            if locked_wallet.available_balance < package_delta:
                raise InsufficientBalanceError(
                    f"Insufficient available balance: required {package_delta}, "
                    f"available {locked_wallet.available_balance}."
                )
        if package_delta < Decimal("0.00"):
            needed = abs(package_delta)
            if locked_wallet.package_balance < needed:
                raise InsufficientBalanceError(
                    f"Insufficient package balance: required {needed}, "
                    f"package_balance={locked_wallet.package_balance}."
                )
        if settled_delta < Decimal("0.00"):
            needed = abs(settled_delta)
            if locked_wallet.settled_balance < needed:
                raise InsufficientBalanceError(
                    f"Insufficient settled balance: required {needed}, "
                    f"settled_balance={locked_wallet.settled_balance}."
                )

        update_fields = ["package_balance", "updated_at"]
        locked_wallet.package_balance += package_delta
        if settled_delta != Decimal("0.00"):
            locked_wallet.settled_balance += settled_delta
            update_fields.append("settled_balance")
        locked_wallet.save(update_fields=update_fields)

        reference_id = _resolve_package_reference_id(
            booking=booking,
            metadata=metadata,
            idempotency_key=idempotency_key,
        )
        entry = LedgerEntry.objects.create(
            tenant=locked_wallet.tenant,
            wallet=locked_wallet,
            entry_type=entry_type,
            amount=amount,
            settled_after=locked_wallet.settled_balance,
            reserved_after=locked_wallet.reserved_balance,
            package_after=locked_wallet.package_balance,
            idempotency_key=idempotency_key,
            reference_id=reference_id,
            description=description[:255],
        )

        if emit_ws_event:
            schedule_wallet_balance_updated(
                locked_wallet,
                entry_id=entry.id,
                entry_type=entry_type,
                amount=amount,
            )

        _sync_wallet_instance(wallet, locked_wallet)
        return entry


def lock_package_funds(
    wallet: Wallet,
    amount: Decimal,
    *,
    idempotency_key: str,
    description: str,
    metadata: dict | None = None,
    emit_ws_event: bool = True,
) -> LedgerEntry:
    """Lock funds from available_balance into package_balance via PACKAGE_LOCK."""
    return _apply_package_wallet_mutation(
        wallet=wallet,
        amount=amount,
        entry_type=LedgerEntry.EntryType.PACKAGE_LOCK,
        settled_delta=Decimal("0.00"),
        package_delta=amount,
        idempotency_key=idempotency_key,
        description=description,
        metadata=metadata,
        emit_ws_event=emit_ws_event,
        block_if_frozen=True,
    )


def consume_package_funds(
    wallet: Wallet,
    amount: Decimal,
    *,
    idempotency_key: str,
    description: str,
    entry_type: str = LedgerEntry.EntryType.PACKAGE_CONSUME,
    booking: "Booking | None" = None,
    metadata: dict | None = None,
    emit_ws_event: bool = True,
) -> LedgerEntry:
    """
    Consume package funds from settled_balance and package_balance via
    PACKAGE_CONSUME, PACKAGE_CLAWBACK, or PACKAGE_EXPIRE_FORFEIT.
    """
    if entry_type not in ALLOWED_PACKAGE_CONSUME_ENTRY_TYPES:
        raise InvalidEntryTypeError(
            f"Entry type {entry_type!r} is not allowed for consume_package_funds. "
            f"Allowed: {sorted(ALLOWED_PACKAGE_CONSUME_ENTRY_TYPES)}"
        )
    return _apply_package_wallet_mutation(
        wallet=wallet,
        amount=amount,
        entry_type=entry_type,
        settled_delta=-amount,
        package_delta=-amount,
        idempotency_key=idempotency_key,
        description=description,
        booking=booking,
        metadata=metadata,
        emit_ws_event=emit_ws_event,
        block_if_frozen=False,
    )


def release_package_funds(
    wallet: Wallet,
    amount: Decimal,
    *,
    idempotency_key: str,
    description: str,
    metadata: dict | None = None,
    emit_ws_event: bool = True,
) -> LedgerEntry:
    """Release funds from package_balance back to available_balance via PACKAGE_RELEASE."""
    return _apply_package_wallet_mutation(
        wallet=wallet,
        amount=amount,
        entry_type=LedgerEntry.EntryType.PACKAGE_RELEASE,
        settled_delta=Decimal("0.00"),
        package_delta=-amount,
        idempotency_key=idempotency_key,
        description=description,
        metadata=metadata,
        emit_ws_event=emit_ws_event,
        block_if_frozen=False,
    )


def waive_package_funds(
    wallet: Wallet,
    amount: Decimal,
    *,
    idempotency_key: str,
    description: str,
    booking: "Booking | None" = None,
    metadata: dict | None = None,
    emit_ws_event: bool = True,
) -> LedgerEntry:
    """Restore consumed package funds into settled_balance and package_balance via PACKAGE_WAIVER."""
    return _apply_package_wallet_mutation(
        wallet=wallet,
        amount=amount,
        entry_type=LedgerEntry.EntryType.PACKAGE_WAIVER,
        settled_delta=amount,
        package_delta=amount,
        idempotency_key=idempotency_key,
        description=description,
        booking=booking,
        metadata=metadata,
        emit_ws_event=emit_ws_event,
        block_if_frozen=False,
    )
