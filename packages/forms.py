from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError

from packages.models import PackageOffer
from packages.services import resolve_offer_price

User = get_user_model()


class StandardPackageOfferForm(forms.ModelForm):
    """Teacher form for configuring a seeded STANDARD PackageOffer tier."""

    class Meta:
        model = PackageOffer
        fields = ["title", "discount_percent", "validity_days", "is_active"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control form-control-sm"}),
            "discount_percent": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "step": "0.01",
                    "min": "0.00",
                    "max": "90.00",
                }
            ),
            "validity_days": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "min": "1",
                    "max": "365",
                    "placeholder": "Never expires",
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, teacher=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.teacher = teacher or getattr(self.instance, "teacher", None)
        self.fields["discount_percent"].required = True

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned

        probe = PackageOffer(
            tenant=self.instance.tenant,
            teacher=self.teacher,
            title=cleaned.get("title") or self.instance.title,
            offer_kind=PackageOffer.OfferKind.STANDARD,
            duration_minutes=self.instance.duration_minutes,
            lesson_count=self.instance.lesson_count,
            pricing_mode=PackageOffer.PricingMode.DISCOUNT_PERCENT,
            discount_percent=cleaned.get("discount_percent"),
            validity_days=cleaned.get("validity_days"),
            visibility=PackageOffer.Visibility.PUBLIC,
            is_active=bool(cleaned.get("is_active")),
        )
        resolve_offer_price(probe, teacher=self.teacher)
        return cleaned


class StudentEligibleMultipleChoiceField(forms.ModelMultipleChoiceField):
    """Render searchable student display names, usernames, and emails for checkboxes."""

    def label_from_instance(self, obj):
        full_name = obj.get_full_name().strip()
        base = f"{full_name} (@{obj.username})" if full_name else f"@{obj.username}"
        if obj.email:
            return f"{base} · {obj.email}"
        return base


class StudentCheckboxSelectMultiple(forms.CheckboxSelectMultiple):
    """Apply Bootstrap checkbox styling only to inputs, never the outer container."""

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        option["attrs"]["class"] = "form-check-input eligible-student-checkbox"
        instance = getattr(value, "instance", None)
        if instance is not None:
            search_parts = [
                instance.get_full_name().strip(),
                getattr(instance, "username", ""),
                getattr(instance, "email", ""),
            ]
            option["attrs"]["data-search"] = " ".join(p for p in search_parts if p)
        return option


class CustomPackageOfferForm(forms.ModelForm):
    """Teacher form for creating or updating CUSTOM PUBLIC/PRIVATE PackageOffers."""

    eligible_students = StudentEligibleMultipleChoiceField(
        queryset=User.objects.none(),
        required=False,
        widget=StudentCheckboxSelectMultiple(
            attrs={"class": "eligible-students-widget"}
        ),
        help_text="Required when Visibility is Private.",
    )

    class Meta:
        model = PackageOffer
        fields = [
            "title",
            "description",
            "duration_minutes",
            "lesson_count",
            "pricing_mode",
            "discount_percent",
            "fixed_total_price",
            "validity_days",
            "visibility",
            "eligible_students",
            "is_active",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control form-control-sm"}),
            "description": forms.Textarea(
                attrs={"class": "form-control form-control-sm", "rows": 2}
            ),
            "duration_minutes": forms.Select(
                attrs={"class": "form-select form-select-sm"}
            ),
            "lesson_count": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "min": "2",
                    "max": "100",
                }
            ),
            "pricing_mode": forms.Select(attrs={"class": "form-select form-select-sm"}),
            "discount_percent": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "step": "0.01",
                    "min": "0.00",
                    "max": "90.00",
                }
            ),
            "fixed_total_price": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "step": "0.01",
                    "min": "1.00",
                }
            ),
            "validity_days": forms.NumberInput(
                attrs={
                    "class": "form-control form-control-sm",
                    "min": "1",
                    "max": "365",
                    "placeholder": "Optional (leave blank for no expiration)",
                }
            ),
            "visibility": forms.Select(attrs={"class": "form-select form-select-sm"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, tenant=None, teacher=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tenant = tenant or getattr(self.instance, "tenant", None)
        self.teacher = teacher or getattr(self.instance, "teacher", None)
        self.fields["eligible_students"].queryset = User.objects.filter(
            role=User.Role.STUDENT,
            is_active=True,
            is_staff=False,
            is_superuser=False,
        ).order_by("first_name", "last_name", "username")

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned

        pricing_mode = cleaned.get("pricing_mode")
        discount_percent = cleaned.get("discount_percent")
        fixed_total_price = cleaned.get("fixed_total_price")

        if pricing_mode == PackageOffer.PricingMode.DISCOUNT_PERCENT:
            if discount_percent is None:
                self.add_error(
                    "discount_percent",
                    "Discount percent is required for percentage pricing.",
                )
            cleaned["fixed_total_price"] = None
        elif pricing_mode == PackageOffer.PricingMode.FIXED_PRICE:
            if fixed_total_price is None:
                self.add_error(
                    "fixed_total_price",
                    "Fixed total price is required for fixed pricing.",
                )
            cleaned["discount_percent"] = None

        visibility = cleaned.get("visibility")
        eligible_students = cleaned.get("eligible_students")
        if visibility == PackageOffer.Visibility.PRIVATE:
            if not eligible_students or not eligible_students.exists():
                self.add_error(
                    "eligible_students",
                    "Select at least one eligible student for a Private offer.",
                )
        else:
            cleaned["eligible_students"] = User.objects.none()

        if self.errors or self.teacher is None:
            return cleaned

        probe = PackageOffer(
            tenant=self.tenant,
            teacher=self.teacher,
            title=cleaned.get("title") or "",
            offer_kind=PackageOffer.OfferKind.CUSTOM,
            duration_minutes=cleaned.get("duration_minutes"),
            lesson_count=cleaned.get("lesson_count"),
            pricing_mode=pricing_mode,
            discount_percent=cleaned.get("discount_percent"),
            fixed_total_price=cleaned.get("fixed_total_price"),
            validity_days=cleaned.get("validity_days"),
            visibility=visibility,
            is_active=bool(cleaned.get("is_active")),
        )
        try:
            resolve_offer_price(probe, teacher=self.teacher)
        except ValidationError as exc:
            msg = exc.message if hasattr(exc, "message") else str(exc)
            raise ValidationError(msg)

        return cleaned


class ExtendPackageExpiryForm(forms.Form):
    """Validates teacher expiry extension submissions."""

    new_expires_date = forms.DateField(required=True)
    reason = forms.CharField(required=True, max_length=255)

    def clean_reason(self) -> str:
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise ValidationError("A non-empty reason is required.")
        return reason
