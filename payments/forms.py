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
    list_resolvable_manual_topup_offers,
    resolve_offer_price,
    validate_manual_topup_offer_eligibility,
)
from payments.models import Payment
from payments.services import (
    DUPLICATE_PAYOUT_EXTERNAL_REF_ERROR,
    build_manual_external_id,
    get_dust_threshold,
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


class StudentPickerSelect(forms.Select):
    """Select widget attaching option `data-search` metadata for `[data-student-picker]`."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        instance = getattr(value, "instance", None)
        if instance is not None:
            search_parts = [
                get_user_display_name(instance),
                getattr(instance, "username", ""),
                getattr(instance, "email", ""),
            ]
            option["attrs"]["data-search"] = " ".join(p for p in search_parts if p)
        return option


class StudentChoiceField(forms.ModelChoiceField):
    """Displays student full name (or username) alongside email in select options."""

    def label_from_instance(self, obj):
        display = get_user_display_name(obj)
        if obj.email:
            return f"{display} ({obj.email})"
        return display


class ManualTopUpOfferChoiceField(forms.ModelChoiceField):
    """Displays active PackageOffer title, lesson details, and resolved price."""

    def __init__(self, *args, resolved_prices=None, **kwargs):
        self.resolved_prices = resolved_prices or {}
        super().__init__(*args, **kwargs)

    def label_from_instance(self, obj):
        visibility_tag = (
            " [Private]" if obj.visibility == PackageOffer.Visibility.PRIVATE else ""
        )
        resolved = self.resolved_prices.get(obj.id)
        if resolved is None:
            try:
                resolved = resolve_offer_price(obj)
            except ValidationError:
                resolved = None
        price_suffix = f" (${resolved.total_price:.2f})" if resolved is not None else ""
        return (
            f"{obj.title}{visibility_tag} — "
            f"{obj.lesson_count}x {obj.duration_minutes}m"
            f"{price_suffix}"
        )


class ManualTopUpForm(forms.Form):
    """Validates teacher-initiated manual top-up submissions."""

    student = StudentChoiceField(
        queryset=User.objects.none(),
        empty_label="Select a student...",
        widget=StudentPickerSelect(
            attrs={
                "class": "form-select",
                "id": "manualTopupStudent",
                "data-student-picker": "single",
                "required": True,
            }
        ),
    )
    target_offer = ManualTopUpOfferChoiceField(
        queryset=PackageOffer.objects.none(),
        required=False,
        empty_label="Wallet balance only (or single lesson)",
        label="Activate Lesson Package (Optional)",
        widget=forms.Select(
            attrs={
                "class": "form-select",
                "id": "manualTopupTargetOffer",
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
                "placeholder": "15.00",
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

    def __init__(self, *args, tenant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.fields["student"].queryset = User.objects.filter(
            role=User.Role.STUDENT,
            is_active=True,
            is_staff=False,
            is_superuser=False,
        ).order_by("first_name", "last_name", "username")
        if tenant is not None:
            resolvables = list_resolvable_manual_topup_offers(tenant)
            resolvable_ids = [offer.id for offer, _ in resolvables]
            self.fields["target_offer"].resolved_prices = {
                offer.id: resolved for offer, resolved in resolvables
            }
            self.fields["target_offer"].queryset = PackageOffer.objects.filter(
                id__in=resolvable_ids
            ).order_by("visibility", "duration_minutes", "lesson_count", "title")
        self.fields["amount"].widget.attrs["min"] = f"{self._dust_threshold():.2f}"

    def _dust_threshold(self) -> Decimal:
        return get_dust_threshold()

    def _min_topup_amount(self) -> Decimal:
        return _resolve_min_topup_amount(self.tenant)

    def clean_amount(self) -> Decimal:
        amount = self.cleaned_data["amount"]
        dust_floor = self._dust_threshold()
        currency = self.tenant.default_currency if self.tenant is not None else "USD"
        if amount <= Decimal("0.00"):
            raise ValidationError("Amount must be greater than zero.")
        if amount < dust_floor:
            raise ValidationError(
                f"Amount must be at least ${dust_floor:.2f} {currency}."
            )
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

        target_offer = cleaned_data.get("target_offer")
        student = cleaned_data.get("student")
        amount = cleaned_data.get("amount")
        if target_offer is not None and student is not None and self.tenant is not None:
            try:
                resolved = validate_manual_topup_offer_eligibility(
                    tenant=self.tenant,
                    student=student,
                    target_offer=target_offer,
                )
            except ValidationError as exc:
                self.add_error("target_offer", exc)
            else:
                wallet = Wallet.objects.filter(tenant=self.tenant, user=student).first()
                if wallet is not None and wallet.is_frozen:
                    self.add_error(
                        None,
                        "Student wallet is currently frozen and cannot activate a package.",
                    )
                elif amount is not None:
                    available = (
                        wallet.available_balance
                        if wallet is not None
                        else Decimal("0.00")
                    )
                    if available + amount < resolved.total_price:
                        shortfall = (resolved.total_price - available).quantize(
                            Decimal("0.01")
                        )
                        self.add_error(
                            "amount",
                            (
                                f"Student available balance (${available:.2f}) plus top-up "
                                f"(${amount:.2f}) is below the ${resolved.total_price:.2f} "
                                f"package price (at least ${shortfall:.2f} needed)."
                            ),
                        )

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
        is_staff=False,
        is_superuser=False,
    ).order_by("first_name", "last_name", "username")


class AssignCryptoDepositForm(forms.Form):
    """Validates selecting an active student for an unasserted crypto deposit."""

    student = StudentChoiceField(
        queryset=User.objects.none(),
        empty_label="Select a student...",
        widget=StudentPickerSelect(
            attrs={
                "class": "form-select",
                "id": "assignCryptoStudent",
                "data-student-picker": "single",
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
        widget=StudentPickerSelect(
            attrs={
                "class": "form-select",
                "id": "manualCryptoCreditStudent",
                "data-student-picker": "single",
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
