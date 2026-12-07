from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import get_default_min_topup_amount
from booking.models import Booking
from packages.models import PackageOffer
from packages.services import (
    resolve_offer_price,
    validate_manual_topup_offer_eligibility,
)
from payments.models import Payment
from payments.services import (
    DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR,
    build_manual_external_id,
    get_user_display_name,
    has_duplicate_payout_external_ref,
    validate_bep20_address,
)
from wallet.models import Wallet

User = get_user_model()

DUPLICATE_REFERENCE_ERROR = (
    "A manual deposit with this receipt reference has already been credited."
)
DUPLICATE_IDEMPOTENCY_ERROR = (
    "This submission token has already been used for another deposit."
)


def _resolve_min_topup_amount(tenant) -> Decimal:
    if tenant is not None:
        return tenant.min_topup_amount
    return get_default_min_topup_amount()


def _validate_min_topup_amount(amount: Decimal, tenant) -> Decimal:
    min_amount = _resolve_min_topup_amount(tenant)
    currency = tenant.default_currency if tenant is not None else "USD"
    if amount <= Decimal("0.00"):
        raise ValidationError("Amount must be greater than zero.")
    if amount < min_amount:
        raise ValidationError(f"Amount must be at least ${min_amount:.2f} {currency}.")
    return amount


class StudentChoiceField(forms.ModelChoiceField):
    """Displays student full name (or username) alongside email in select options."""

    def label_from_instance(self, obj):
        display = get_user_display_name(obj)
        if obj.email:
            return f"{display} ({obj.email})"
        return display


class PackageOfferChoiceField(forms.ModelChoiceField):
    """Displays clean PackageOffer title and resolved total price in select options."""

    def __init__(self, *args, teacher=None, **kwargs):
        self.teacher = teacher
        super().__init__(*args, **kwargs)

    def label_from_instance(self, obj):
        try:
            resolved = resolve_offer_price(obj, teacher=self.teacher)
            price_part = f" — ${resolved.total_price:.2f}"
        except ValidationError:
            price_part = ""
        visibility_part = (
            " (Private)" if obj.visibility == PackageOffer.Visibility.PRIVATE else ""
        )
        return f"{obj.title}{price_part}{visibility_part}"


class ManualTopUpForm(forms.Form):
    """Validates teacher-initiated manual top-up submissions."""

    student = StudentChoiceField(
        queryset=User.objects.none(),
        empty_label="Select a student...",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "manualTopupStudent",
                "required": True,
            }
        ),
    )
    amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "id": "manualTopupAmount",
                "step": "0.01",
                "placeholder": "20.00",
                "required": True,
            }
        ),
    )
    reference_id = forms.CharField(
        max_length=128,
        required=True,
        label="Receipt / Transaction Reference",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "manualTopupReference",
                "placeholder": "e.g. TXHASH or bank receipt reference",
                "required": True,
            }
        ),
    )
    notes = forms.CharField(
        required=False,
        max_length=500,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "manualTopupNotes",
                "rows": 2,
                "placeholder": "Optional verification notes",
            }
        ),
    )
    idempotency_key = forms.CharField(
        required=False,
        max_length=128,
        widget=forms.HiddenInput(attrs={"id": "manualTopupIdempotencyKey"}),
    )
    target_offer = PackageOfferChoiceField(
        queryset=PackageOffer.objects.none(),
        required=False,
        empty_label="None (General wallet credit)",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "manualTopupTargetOffer",
            }
        ),
    )

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.fields["target_offer"].teacher = (
            getattr(tenant, "teacher_profile", None) if tenant is not None else None
        )
        self.fields["student"].queryset = User.objects.filter(
            role=User.Role.STUDENT,
            is_active=True,
        ).order_by("first_name", "last_name", "username")
        if tenant is not None:
            self.fields["target_offer"].queryset = PackageOffer.objects.filter(
                tenant=tenant,
                is_active=True,
            ).order_by("sort_order", "id")
        self.fields["amount"].widget.attrs["min"] = f"{self._min_topup_amount():.2f}"

    def _min_topup_amount(self) -> Decimal:
        return _resolve_min_topup_amount(self.tenant)

    def clean_amount(self) -> Decimal:
        amount = self.cleaned_data["amount"]
        if amount <= Decimal("0.00"):
            raise ValidationError("Amount must be greater than zero.")
        return amount

    def clean_reference_id(self) -> str:
        ref = (self.cleaned_data.get("reference_id") or "").strip()
        if not ref:
            raise ValidationError("Receipt / Transaction Reference is required.")
        return ref

    def clean(self):
        cleaned_data = super().clean()
        clean_ref = cleaned_data.get("reference_id")
        idem_key = (cleaned_data.get("idempotency_key") or "").strip()
        cleaned_data["idempotency_key"] = idem_key

        amount = cleaned_data.get("amount")
        student = cleaned_data.get("student")
        target_offer = cleaned_data.get("target_offer")
        has_offer_error = "target_offer" in self.errors

        if amount is not None and target_offer is None and not has_offer_error:
            min_amount = self._min_topup_amount()
            currency = (
                self.tenant.default_currency if self.tenant is not None else "USD"
            )
            if amount < min_amount:
                self.add_error(
                    "amount",
                    f"Amount must be at least ${min_amount:.2f} {currency}.",
                )

        if (
            target_offer is not None
            and not has_offer_error
            and student is not None
            and self.tenant is not None
        ):
            try:
                resolved = validate_manual_topup_offer_eligibility(
                    tenant=self.tenant,
                    student=student,
                    target_offer=target_offer,
                )
            except ValidationError as exc:
                self.add_error("target_offer", exc.messages[0])
            else:
                if amount is not None:
                    wallet = Wallet.objects.filter(
                        tenant=self.tenant,
                        user=student,
                        currency=self.tenant.default_currency,
                    ).first()
                    if wallet is not None and wallet.is_frozen:
                        self.add_error(
                            "student",
                            "This student's wallet is currently frozen.",
                        )
                    else:
                        available = (
                            wallet.available_balance
                            if wallet is not None
                            else Decimal("0.00")
                        )
                        if available + amount < resolved.total_price:
                            self.add_error(
                                "amount",
                                (
                                    f"Available balance (${available:.2f}) plus top-up "
                                    f"(${amount:.2f}) is less than the package total "
                                    f"(${resolved.total_price:.2f})."
                                ),
                            )

        if clean_ref and self.tenant is not None:
            external_id = build_manual_external_id(self.tenant.id, clean_ref)
            existing = Payment.objects.filter(external_id=external_id).first()
            if existing is not None:
                existing_idem = (existing.raw_metadata or {}).get("idempotency_key")
                if not idem_key or existing_idem != idem_key:
                    self.add_error("reference_id", DUPLICATE_REFERENCE_ERROR)
            elif idem_key:
                conflicting = Payment.objects.filter(
                    tenant=self.tenant,
                    raw_metadata__idempotency_key=idem_key,
                ).first()
                if conflicting is not None:
                    self.add_error("reference_id", DUPLICATE_IDEMPOTENCY_ERROR)

        return cleaned_data


class CompletePayoutForm(forms.Form):
    """Validates external transaction hash / reference when completing a payout."""

    txhash = forms.CharField(
        max_length=128,
        required=True,
        label="Transaction Hash / External Reference",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "completePayoutTxhash",
                "placeholder": "e.g. 0x... transaction hash or reference ID",
                "required": True,
            }
        ),
    )

    def __init__(self, *args, payout=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.payout = payout

    def clean_txhash(self) -> str:
        txhash = (self.cleaned_data.get("txhash") or "").strip()
        if not txhash:
            raise ValidationError("Transaction hash / external reference is required.")

        if self.payout is not None and has_duplicate_payout_external_ref(
            provider=self.payout.provider,
            external_ref=txhash,
            exclude_payout_id=self.payout.pk,
        ):
            raise ValidationError(DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR)

        return txhash


class RejectPayoutForm(forms.Form):
    """Validates mandatory reason when declining a refund request."""

    # Bounded at 200 chars so the formatted LedgerEntry.description stays within 255 chars.
    reason = forms.CharField(
        max_length=200,
        required=True,
        label="Reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "rejectPayoutReason",
                "rows": 3,
                "maxlength": 200,
                "placeholder": "Explain why this refund request is being declined...",
                "required": True,
            }
        ),
    )

    def clean_reason(self) -> str:
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise ValidationError("Please provide a reason for declining this refund.")
        return reason


class ResolveDisputeForm(forms.Form):
    """Validates teacher dispute resolution decision."""

    ALLOWED_RESOLUTIONS = (
        Booking.DisputeResolution.STUDENT_FAVOR,
        Booking.DisputeResolution.TEACHER_FAVOR,
    )

    resolution = forms.ChoiceField(
        choices=[
            (Booking.DisputeResolution.STUDENT_FAVOR, "Resolve in Student Favor"),
            (Booking.DisputeResolution.TEACHER_FAVOR, "Resolve in Teacher Favor"),
        ],
        required=True,
        widget=forms.HiddenInput(attrs={"id": "resolveDisputeResolution"}),
    )

    def clean_resolution(self) -> str:
        resolution = (self.cleaned_data.get("resolution") or "").strip()
        if resolution not in self.ALLOWED_RESOLUTIONS:
            raise ValidationError("Resolution must be STUDENT_FAVOR or TEACHER_FAVOR.")
        return resolution


class ReceivingAddressForm(forms.Form):
    """Validates BEP-20 USDT receiving address updates and password re-authentication."""

    address = forms.CharField(
        max_length=128,
        required=True,
        label="New BEP-20 Wallet Address",
        widget=forms.TextInput(
            attrs={
                "class": "form-control font-monospace",
                "id": "receivingAddressInput",
                "placeholder": "0x...",
                "autocomplete": "off",
                "required": True,
            }
        ),
    )
    current_password = forms.CharField(
        required=True,
        label="Current Account Password",
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "id": "receivingAddressPassword",
                "placeholder": "Enter your current password to authorize",
                "autocomplete": "current-password",
                "required": True,
            }
        ),
    )

    def clean_address(self) -> str:
        return validate_bep20_address(self.cleaned_data.get("address", ""))


class StudentTopUpInitiateForm(forms.Form):
    """Validates student-submitted deposit amount against tenant.min_topup_amount."""

    amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=True,
    )

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant

    def clean_amount(self) -> Decimal:
        return _validate_min_topup_amount(self.cleaned_data["amount"], self.tenant)


class StudentTopUpClaimForm(forms.Form):
    """Validates optional transaction reference and transfer timestamp for a top-up claim."""

    txhash = forms.CharField(
        max_length=128,
        required=False,
    )
    paid_at = forms.CharField(
        required=False,
    )

    def __init__(self, *args, viewer_tz: ZoneInfo | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.viewer_tz = viewer_tz or ZoneInfo("UTC")

    def clean_txhash(self) -> str:
        return (self.cleaned_data.get("txhash") or "").strip()

    def clean_paid_at(self):
        raw = (self.cleaned_data.get("paid_at") or "").strip()
        if not raw:
            return None

        parsed: datetime | None = None
        for fmt in (None, "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = (
                    datetime.fromisoformat(raw)
                    if fmt is None
                    else datetime.strptime(raw, fmt)
                )
                break
            except ValueError:
                continue

        if parsed is None:
            raise ValidationError("Enter a valid transfer date and time.")

        if timezone.is_naive(parsed):
            parsed = parsed.replace(tzinfo=self.viewer_tz)

        if parsed > timezone.now() + timezone.timedelta(minutes=5):
            raise ValidationError("Transfer timestamp cannot be in the future.")

        return parsed


class StudentRefundRequestForm(forms.Form):
    """Validates student refund (payout) request form inputs."""

    amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=True,
        label="Refund Amount",
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "id": "refundAmountInput",
                "step": "0.01",
                "min": "0.01",
                "placeholder": "0.00",
                "required": True,
            }
        ),
    )
    destination = forms.CharField(
        max_length=128,
        required=True,
        label="Destination Payment Details",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "refundDestinationInput",
                "maxlength": 128,
                "placeholder": "BEP-20 USDT wallet address or bank account details",
                "required": True,
            }
        ),
    )
    notes = forms.CharField(
        max_length=500,
        required=False,
        label="Notes (Optional)",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "refundNotesInput",
                "rows": 2,
                "maxlength": 500,
                "placeholder": "Optional notes for your teacher",
            }
        ),
    )

    def __init__(self, *args, available_balance: Decimal | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.available_balance = available_balance
        if available_balance is not None and available_balance > Decimal("0.00"):
            self.fields["amount"].widget.attrs["max"] = f"{available_balance:.2f}"

    def clean_amount(self) -> Decimal:
        amount = self.cleaned_data["amount"]
        if amount <= Decimal("0.00"):
            raise ValidationError("Refund amount must be greater than $0.00.")
        if self.available_balance is not None and amount > self.available_balance:
            raise ValidationError(
                f"Refund amount cannot exceed your available balance (${self.available_balance:.2f})."
            )
        return amount

    def clean_destination(self) -> str:
        destination = (self.cleaned_data.get("destination") or "").strip()
        if not destination:
            raise ValidationError("Destination payment details are required.")
        return destination

    def clean_notes(self) -> str:
        return (self.cleaned_data.get("notes") or "").strip()


def _active_students_queryset():
    return User.objects.filter(
        role=User.Role.STUDENT,
        is_active=True,
    ).order_by("first_name", "last_name", "username")


class AssignCryptoDepositForm(forms.Form):
    """Validates selecting an active student for an unasserted crypto deposit."""

    student = StudentChoiceField(
        queryset=User.objects.none(),
        empty_label="Select a student...",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "assignCryptoStudent",
                "required": True,
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = _active_students_queryset()


class ManualCryptoCreditForm(forms.Form):
    """
    Validates explicit USD amount and mandatory audit/override note for
    wrong_token manual credits and rpc_verification_pending manual overrides.
    """

    student = StudentChoiceField(
        queryset=User.objects.none(),
        empty_label="Select a student...",
        required=False,
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "manualCryptoCreditStudent",
            }
        ),
    )
    amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "id": "manualCryptoCreditAmount",
                "step": "0.01",
                "min": "0.01",
                "placeholder": "0.00",
                "required": True,
            }
        ),
    )
    notes = forms.CharField(
        max_length=500,
        required=True,
        label="Audit Notes",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "manualCryptoCreditNotes",
                "rows": 3,
                "maxlength": 500,
                "placeholder": "Document verification evidence or conversion basis...",
                "required": True,
            }
        ),
    )

    def __init__(self, *args, require_student: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.require_student = require_student
        self.fields["student"].queryset = _active_students_queryset()
        self.fields["student"].required = require_student

    def clean_amount(self) -> Decimal:
        amount = self.cleaned_data["amount"]
        if amount <= Decimal("0.00"):
            raise ValidationError("Amount must be greater than $0.00.")
        return amount

    def clean_notes(self) -> str:
        notes = (self.cleaned_data.get("notes") or "").strip()
        if not notes:
            raise ValidationError("Audit justification notes are required.")
        return notes


class RejectCryptoDepositForm(forms.Form):
    """Validates mandatory rejection reason when permanently rejecting a crypto deposit."""

    reason = forms.CharField(
        max_length=200,
        required=True,
        label="Rejection Reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "rejectCryptoReason",
                "rows": 3,
                "maxlength": 200,
                "placeholder": "Explain why this deposit is being rejected...",
                "required": True,
            }
        ),
    )

    def clean_reason(self) -> str:
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise ValidationError("Rejection reason is required.")
        return reason


class DeclineTopUpClaimForm(forms.Form):
    """Validates mandatory reason when declining a manual Payment Claim."""

    reason = forms.CharField(
        max_length=200,
        required=True,
        label="Decline Reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "id": "declineClaimReason",
                "rows": 3,
                "maxlength": 200,
                "placeholder": "Explain why this payment claim is being declined...",
                "required": True,
            }
        ),
    )

    def clean_reason(self) -> str:
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise ValidationError(
                "Please provide a reason for declining this payment claim."
            )
        return reason
