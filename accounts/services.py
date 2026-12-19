import logging
from decimal import Decimal
from importlib import import_module
from typing import TYPE_CHECKING

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import SocialAccount, StudentProfile, Tenant
from booking.models import Booking
from packages.models import StudentPackage
from payments.models import Payout
from wallet.models import Wallet

if TYPE_CHECKING:
    from accounts.models import User as UserType

logger = logging.getLogger(__name__)


def format_validation_error(exc: ValidationError) -> str:
    """Format a Django ValidationError into a single human-readable string."""
    return "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)


def _anonymized_email(user_id: int) -> str:
    return f"deleted_{user_id}@anonymized.local"


def _flush_user_sessions(user_id: int) -> None:
    """Invalidate all stored sessions belonging to the given user via SessionStore."""
    if not apps.is_installed("django.contrib.sessions"):
        return

    from django.contrib.sessions.models import Session

    session_engine = import_module(settings.SESSION_ENGINE)
    session_store = session_engine.SessionStore()
    target_user_id = str(user_id)

    matching_keys: list[str] = []
    for session in Session.objects.filter(expire_date__gte=timezone.now()).iterator():
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id", "")) == target_user_id:
            matching_keys.append(session.session_key)

    for session_key in matching_keys:
        session_store.delete(session_key=session_key)


def _format_blocker_amount(amount: Decimal, currency: str) -> str:
    if currency == "USD":
        return f"${amount:.2f}"
    return f"{amount:.2f} {currency}"


def _collect_deactivation_blockers(
    user: "UserType", *, for_update: bool = False
) -> list[dict]:
    """Collect structured deactivation blockers as the single source of truth."""
    UserModel = get_user_model()
    blockers: list[dict] = []

    if not user.is_active and user.email == _anonymized_email(user.id):
        blockers.append(
            {
                "code": "already_deactivated",
                "technical_message": "User account is already deactivated and anonymized.",
            }
        )
        return blockers

    if user.is_superuser:
        blockers.append(
            {
                "code": "superuser",
                "technical_message": (
                    "Cannot deactivate a superuser account. Revoke superuser privileges "
                    "before deactivation."
                ),
            }
        )
    if user.is_staff:
        blockers.append(
            {
                "code": "staff",
                "technical_message": (
                    "Cannot deactivate a staff account. Revoke staff privileges before "
                    "deactivation."
                ),
            }
        )
    if (
        user.role == UserModel.Role.TEACHER
        or Tenant.objects.filter(teacher_profile__user_id=user.pk).exists()
    ):
        blockers.append(
            {
                "code": "teacher",
                "technical_message": (
                    "Cannot deactivate a teacher or tenant owner account. Close or "
                    "transfer the tenant before deactivation."
                ),
            }
        )

    wallet_qs = Wallet.objects.filter(user=user).order_by("id")
    if for_update:
        wallet_qs = wallet_qs.select_for_update()
    for wallet in wallet_qs:
        if wallet.reserved_balance != Decimal("0.00"):
            blockers.append(
                {
                    "code": "wallet_reserved",
                    "wallet_id": wallet.id,
                    "amount": wallet.reserved_balance,
                    "currency": wallet.currency,
                    "technical_message": (
                        f"Cannot deactivate user: wallet #{wallet.id} has an active reserved "
                        f"balance of {wallet.reserved_balance} {wallet.currency}. Settle, "
                        "release, or cancel all active booking or payout holds before deactivation."
                    ),
                }
            )
        if wallet.package_balance != Decimal("0.00"):
            blockers.append(
                {
                    "code": "wallet_package",
                    "wallet_id": wallet.id,
                    "amount": wallet.package_balance,
                    "currency": wallet.currency,
                    "technical_message": (
                        f"Cannot deactivate user: wallet #{wallet.id} has an active package "
                        f"balance of {wallet.package_balance} {wallet.currency}. Cancel, exhaust, "
                        "or forfeit all lesson packages before deactivation."
                    ),
                }
            )
        if wallet.available_balance != Decimal("0.00"):
            blockers.append(
                {
                    "code": "wallet_available",
                    "wallet_id": wallet.id,
                    "amount": wallet.available_balance,
                    "currency": wallet.currency,
                    "technical_message": (
                        f"Cannot deactivate user: wallet #{wallet.id} has an available "
                        f"balance of {wallet.available_balance} {wallet.currency}. Refund or "
                        "settle the remaining funds to 0.00 before deactivation."
                    ),
                }
            )
        if wallet.settled_balance != Decimal("0.00"):
            blockers.append(
                {
                    "code": "wallet_settled",
                    "wallet_id": wallet.id,
                    "amount": wallet.settled_balance,
                    "currency": wallet.currency,
                    "technical_message": (
                        f"Cannot deactivate user: wallet #{wallet.id} has a non-zero settled "
                        f"balance of {wallet.settled_balance} {wallet.currency}. Refund or "
                        "settle the remaining funds to 0.00 before deactivation."
                    ),
                }
            )

    if StudentPackage.objects.filter(
        student=user,
        status__in=[StudentPackage.Status.ACTIVE, StudentPackage.Status.EXPIRED],
        forfeited_at__isnull=True,
    ).exists():
        blockers.append(
            {
                "code": "active_packages",
                "technical_message": (
                    "Cannot deactivate user: account has active or un-forfeited lesson packages. "
                    "Cancel, exhaust, or forfeit all lesson packages before deactivation."
                ),
            }
        )

    student_bookings = Booking.objects.filter(student=user)
    if student_bookings.filter(status=Booking.Status.DISPUTING).exists():
        blockers.append(
            {
                "code": "open_disputes",
                "technical_message": (
                    "Cannot deactivate user: account has open booking disputes. "
                    "Resolve all disputes before deactivation."
                ),
            }
        )
    if student_bookings.filter(
        Q(status__in=[Booking.Status.PENDING, Booking.Status.CONFIRMED])
        | Q(payment_status=Booking.PaymentStatus.RESERVED)
    ).exists():
        blockers.append(
            {
                "code": "pending_bookings",
                "technical_message": (
                    "Cannot deactivate user: account has pending or confirmed bookings. "
                    "Complete or cancel all pending or confirmed bookings before deactivation."
                ),
            }
        )

    return blockers


def get_deactivation_blockers(
    user: "UserType", *, for_update: bool = False
) -> list[str]:
    """Return technical reasons why the user cannot currently be deactivated."""
    return [
        entry["technical_message"]
        for entry in _collect_deactivation_blockers(user, for_update=for_update)
    ]


def get_student_deactivation_blockers(user: "UserType") -> list[dict]:
    """Return deduplicated, student-friendly deactivation blockers derived from core rules."""
    raw_entries = _collect_deactivation_blockers(user)
    if not raw_entries:
        return []

    wallet_codes_by_id: dict[int | None, set[str]] = {}
    for entry in raw_entries:
        if entry["code"].startswith("wallet_"):
            wallet_codes_by_id.setdefault(entry.get("wallet_id"), set()).add(
                entry["code"]
            )

    student_blockers: list[dict] = []
    seen_package_blocker = False

    for entry in raw_entries:
        code = entry["code"]
        if code == "already_deactivated":
            student_blockers.append(
                {
                    "code": code,
                    "message": "Your account is already deactivated.",
                    "action_url_name": None,
                    "action_label": None,
                }
            )
        elif code in {"superuser", "staff", "teacher"}:
            student_blockers.append(
                {
                    "code": code,
                    "message": "This account role cannot be deactivated from Student Settings.",
                    "action_url_name": None,
                    "action_label": None,
                }
            )
        elif code == "wallet_available":
            amt = _format_blocker_amount(entry["amount"], entry["currency"])
            student_blockers.append(
                {
                    "code": code,
                    "message": (
                        f"Your wallet still has {amt} available. Please request a refund "
                        "or use your remaining balance before deactivating."
                    ),
                    "action_url_name": "wallet:student_wallet",
                    "action_label": "Go to Wallet",
                }
            )
        elif code == "wallet_reserved":
            amt = _format_blocker_amount(entry["amount"], entry["currency"])
            student_blockers.append(
                {
                    "code": code,
                    "message": (
                        f"You have {amt} reserved for pending or upcoming lessons. "
                        "Complete or cancel those bookings before deactivating."
                    ),
                    "action_url_name": "wallet:student_wallet",
                    "action_label": "Go to Wallet",
                }
            )
        elif code == "wallet_settled":
            wallet_codes = wallet_codes_by_id.get(entry.get("wallet_id"), set())
            if wallet_codes & {"wallet_available", "wallet_reserved", "wallet_package"}:
                continue
            amt = _format_blocker_amount(entry["amount"], entry["currency"])
            student_blockers.append(
                {
                    "code": code,
                    "message": (
                        f"Your wallet has a remaining balance of {amt}. Please request a "
                        "refund or settle your balance before deactivating."
                    ),
                    "action_url_name": "wallet:student_wallet",
                    "action_label": "Go to Wallet",
                }
            )
        elif code in {"wallet_package", "active_packages"}:
            if seen_package_blocker:
                continue
            seen_package_blocker = True
            student_blockers.append(
                {
                    "code": "active_packages",
                    "message": (
                        "You still have active or unused lesson packages. Use, cancel, or "
                        "forfeit your lesson packages before deactivating."
                    ),
                    "action_url_name": "packages:student_packages",
                    "action_label": "View My Packages",
                }
            )
        elif code == "open_disputes":
            student_blockers.append(
                {
                    "code": code,
                    "message": (
                        "You have an open booking dispute. Please wait for it to be "
                        "resolved before deactivating."
                    ),
                    "action_url_name": "booking:student_dashboard",
                    "action_label": "View Dashboard",
                }
            )
        elif code == "pending_bookings":
            student_blockers.append(
                {
                    "code": code,
                    "message": (
                        "You have pending or confirmed lessons. Complete or cancel them "
                        "before deactivating."
                    ),
                    "action_url_name": "booking:student_dashboard",
                    "action_label": "View Dashboard",
                }
            )

    return student_blockers


def _validate_deactivation_eligibility(locked_user: "UserType") -> None:
    """Validate protected-account, wallet balance/hold, and booking/dispute guards."""
    blockers = get_deactivation_blockers(locked_user, for_update=True)
    if blockers:
        raise ValidationError(blockers[0])


def _anonymize_user_and_profile(
    locked_user: "UserType",
) -> tuple[object, str] | None:
    """Scrub PII fields on User and clear StudentProfile avatar DB reference."""
    locked_user.is_active = False
    locked_user.set_unusable_password()
    locked_user.email = _anonymized_email(locked_user.id)
    if hasattr(locked_user, "username"):
        locked_user.username = f"deleted_{locked_user.id}"
    locked_user.first_name = "Anonymized"
    locked_user.last_name = "User"
    locked_user.is_email_verified = False
    locked_user.pending_email = None
    locked_user.timezone = "UTC"
    locked_user.save()

    SocialAccount.objects.filter(user=locked_user).delete()

    avatar_to_delete: tuple[object, str] | None = None
    student_profile = (
        StudentProfile.objects.select_for_update().filter(user=locked_user).first()
    )
    if student_profile is not None and student_profile.profile_picture:
        avatar_to_delete = (
            student_profile.profile_picture.storage,
            student_profile.profile_picture.name,
        )
        student_profile.profile_picture = None
        student_profile.save(update_fields=["profile_picture", "updated_at"])

    return avatar_to_delete


def deactivate_and_anonymize_user(
    user: "UserType",
    admin_user: "UserType | None" = None,
) -> None:
    """
    Soft-deactivate a user account and anonymize PII while preserving financial records.
    """
    UserModel = get_user_model()

    with transaction.atomic():
        locked_user = UserModel.objects.select_for_update().get(pk=user.pk)
        _validate_deactivation_eligibility(locked_user)
        avatar_to_delete = _anonymize_user_and_profile(locked_user)

        Payout.objects.filter(
            student=locked_user,
            status=Payout.Status.PENDING_CONFIRMATION,
        ).update(
            status=Payout.Status.EXPIRED,
            confirmation_token_hash=None,
        )

        user_id = locked_user.id
        admin_user_id = admin_user.id if admin_user is not None else None

        def _post_commit() -> None:
            if avatar_to_delete is not None:
                storage, file_name = avatar_to_delete
                if file_name:
                    storage.delete(file_name)
            _flush_user_sessions(user_id)
            logger.info(
                "User deactivated and anonymized: user_id=%s admin_user_id=%s timestamp=%s",
                user_id,
                admin_user_id,
                timezone.now().isoformat(),
            )

        transaction.on_commit(_post_commit)
        user.refresh_from_db()
