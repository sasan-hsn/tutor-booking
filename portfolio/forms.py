from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.forms import BaseInlineFormSet, inlineformset_factory

from accounts.forms import EmailNormalizationAndUniquenessMixin
from accounts.models import User
from accounts.utils import get_timezone_choices
from chat.models import GuestInquiry

from .contacts import (
    CHANNEL_PLATFORM_PLACEHOLDERS,
    MAX_CONTACT_CHANNELS,
    normalize_and_validate_channel,
)
from .models import Certificate, ContactChannel, TeacherProfile


class TeacherAccountSettingsForm(EmailNormalizationAndUniquenessMixin, forms.Form):
    username = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=False)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    profile_picture = forms.ImageField(required=False)
    remove_avatar = forms.BooleanField(required=False, widget=forms.HiddenInput())
    timezone = forms.ChoiceField(choices=[], required=False)

    def __init__(self, *args, user=None, profile=None, **kwargs):
        self.user = user
        self.profile = profile
        super().__init__(*args, **kwargs)
        self.fields["timezone"].choices = [(tz, tz) for tz in get_timezone_choices()]

        if user:
            self.fields["username"].initial = user.username
            self.fields["email"].initial = user.email
            self.fields["first_name"].initial = user.first_name
            self.fields["last_name"].initial = user.last_name
            self.fields["timezone"].initial = user.timezone

        for name, field in self.fields.items():
            if name == "remove_avatar":
                continue
            widget_class = "form-select" if name == "timezone" else "form-control"
            attrs = {"class": widget_class}
            if name == "profile_picture":
                attrs["accept"] = "image/*"
            field.widget.attrs.update(attrs)

    def clean_username(self):
        if "username" not in self.data:
            return self.user.username if self.user else ""
        username = (self.cleaned_data.get("username") or "").strip()
        if not username:
            raise forms.ValidationError("This field is required.")
        if (
            self.user
            and User.objects.exclude(pk=self.user.pk).filter(username=username).exists()
        ):
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean_email(self):
        email = super().clean_email()
        if "email" in self.data and not email:
            raise forms.ValidationError("This field is required.")
        return email

    def save(self):
        if self.profile:
            if self.cleaned_data.get("remove_avatar") and not self.cleaned_data.get(
                "profile_picture"
            ):
                if self.profile.profile_picture:
                    self.profile.profile_picture.delete(save=False)
                self.profile.profile_picture = None
                self.profile.save(update_fields=["profile_picture", "updated_at"])
            elif self.cleaned_data.get("profile_picture"):
                self.profile.profile_picture = self.cleaned_data["profile_picture"]
                self.profile.save()

        email = self.cleaned_data.get("email")
        email_changed = False
        if email and self.user:
            current_email = (self.user.email or "").strip().lower()
            if email != current_email:
                if (self.user.pending_email or "").strip().lower() != email:
                    self.user.pending_email = email
                    email_changed = True

        if self.user:
            if "username" in self.data:
                self.user.username = self.cleaned_data["username"]
            if "first_name" in self.data:
                self.user.first_name = (
                    self.cleaned_data.get("first_name") or ""
                ).strip()
            if "last_name" in self.data:
                self.user.last_name = (self.cleaned_data.get("last_name") or "").strip()
            tz = self.cleaned_data.get("timezone")
            if tz:
                self.user.timezone = tz
            self.user.save()

        return email_changed


class TeacherPortfolioSettingsForm(forms.ModelForm):
    hero_image = forms.ImageField(
        required=False,
        label="Homepage Cover Photo",
        help_text="A large photo shown at the top of your public page.",
        widget=forms.FileInput(attrs={"class": "form-control"}),
    )
    intro_video_aspect = forms.ChoiceField(
        choices=TeacherProfile.VideoAspect.choices,
        required=False,
        label="Intro Video Orientation",
        help_text=(
            "Auto-detect renders YouTube Shorts vertically (9:16) "
            "and standard embeds in widescreen (16:9)."
        ),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    class Meta:
        model = TeacherProfile
        fields = [
            "headline",
            "bio",
            "teaching_philosophy",
            "intro_video_url",
            "intro_video_aspect",
            "hero_image",
            "contact_email",
        ]
        widgets = {
            "headline": forms.TextInput(attrs={"class": "form-control"}),
            "bio": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "teaching_philosophy": forms.Textarea(
                attrs={"class": "form-control", "rows": 4}
            ),
            "intro_video_url": forms.URLInput(attrs={"class": "form-control"}),
            "contact_email": forms.EmailInput(attrs={"class": "form-control"}),
        }

    def clean_intro_video_aspect(self):
        value = self.cleaned_data.get("intro_video_aspect")
        if not value:
            if self.instance and self.instance.intro_video_aspect:
                return self.instance.intro_video_aspect
            return TeacherProfile.VideoAspect.AUTO
        return value


class ContactChannelForm(forms.ModelForm):
    class Meta:
        model = ContactChannel
        fields = ["platform", "custom_label", "value", "sort_order"]
        widgets = {
            "platform": forms.Select(
                attrs={"class": "form-select form-select-sm contact-channel-platform"}
            ),
            "custom_label": forms.TextInput(
                attrs={
                    "class": "form-control form-control-sm contact-channel-custom-label",
                    "placeholder": "Platform name (e.g. Viber)",
                    "maxlength": "40",
                }
            ),
            "value": forms.TextInput(
                attrs={
                    "class": "form-control form-control-sm contact-channel-value",
                    "placeholder": CHANNEL_PLATFORM_PLACEHOLDERS["whatsapp"],
                    "maxlength": "255",
                }
            ),
            "sort_order": forms.HiddenInput(attrs={"class": "contact-channel-order"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        platform = (
            self.data.get(self.add_prefix("platform"))
            if self.is_bound
            else getattr(self.instance, "platform", None)
        ) or ContactChannel.Platform.WHATSAPP
        self.fields["value"].widget.attrs["placeholder"] = (
            CHANNEL_PLATFORM_PLACEHOLDERS.get(
                platform, CHANNEL_PLATFORM_PLACEHOLDERS["other"]
            )
        )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("DELETE"):
            return cleaned_data

        platform = cleaned_data.get("platform") or ""
        value = cleaned_data.get("value") or ""
        custom_label = cleaned_data.get("custom_label") or ""
        try:
            norm_value, norm_label = normalize_and_validate_channel(
                platform, value, custom_label
            )
        except ValidationError as exc:
            if hasattr(exc, "error_dict"):
                for field_name, errors in exc.error_dict.items():
                    for err in errors:
                        self.add_error(
                            field_name if field_name in self.fields else None, err
                        )
            else:
                self.add_error(None, exc)
            return cleaned_data

        cleaned_data["value"] = norm_value
        cleaned_data["custom_label"] = norm_label
        if cleaned_data.get("sort_order") is None:
            cleaned_data["sort_order"] = 0
        return cleaned_data


class BaseContactChannelFormSet(BaseInlineFormSet):
    def _construct_form(self, i, **kwargs):
        form = super()._construct_form(i, **kwargs)
        form.instance._skip_cap_check = True
        return form

    def add_fields(self, form, index):
        super().add_fields(form, index)
        if "DELETE" in form.fields:
            form.fields["DELETE"].widget.attrs.update(
                {"class": "contact-channel-delete d-none"}
            )

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        active_forms = [
            form
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE", False)
        ]
        if len(active_forms) > MAX_CONTACT_CHANNELS:
            raise ValidationError(
                f"You can configure at most {MAX_CONTACT_CHANNELS} contact channels."
            )


ContactChannelFormSet = inlineformset_factory(
    TeacherProfile,
    ContactChannel,
    form=ContactChannelForm,
    formset=BaseContactChannelFormSet,
    extra=0,
    can_delete=True,
    max_num=MAX_CONTACT_CHANNELS,
    validate_max=True,
)


class CertificateForm(forms.ModelForm):
    class Meta:
        model = Certificate
        fields = [
            "title",
            "issued_by",
            "issue_date",
            "certificate_number",
            "credential_url",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Certificate title"}
            ),
            "issued_by": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Issued by"}
            ),
            "issue_date": forms.DateInput(
                attrs={"class": "form-control", "type": "date"}
            ),
            "certificate_number": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Optional"}
            ),
            "credential_url": forms.URLInput(
                attrs={"class": "form-control", "placeholder": "Optional link"}
            ),
        }


class TeacherBookingSettingsForm(forms.ModelForm):
    lesson_price_25 = forms.DecimalField(
        required=False,
        decimal_places=2,
        label="25-minute Lesson Price ($)",
        widget=forms.NumberInput(
            attrs={"class": "form-control", "step": "0.01", "min": "0"}
        ),
    )
    lesson_price = forms.DecimalField(
        required=False,
        decimal_places=2,
        label="50-minute Lesson Price ($)",
        widget=forms.NumberInput(
            attrs={"class": "form-control", "step": "0.01", "min": "0"}
        ),
    )
    trial_price = forms.DecimalField(
        required=False,
        decimal_places=2,
        label="Trial Lesson Price ($)",
        widget=forms.NumberInput(
            attrs={"class": "form-control", "step": "0.01", "min": "0"}
        ),
    )

    class Meta:
        model = TeacherProfile
        fields = [
            "meeting_link",
            "lesson_price_25",
            "lesson_price",
            "offers_trial",
            "trial_price",
            "instant_tutoring_enabled",
        ]
        widgets = {
            "meeting_link": forms.URLInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "https://meet.google.com/xyz-abcd-efg or https://zoom.us/j/...",
                }
            ),
            "offers_trial": forms.CheckboxInput(
                attrs={"class": "form-check-input", "role": "switch"}
            ),
            "instant_tutoring_enabled": forms.CheckboxInput(
                attrs={"class": "form-check-input", "role": "switch"}
            ),
        }

    def clean(self):
        cleaned_data = super().clean()
        offers_trial = cleaned_data.get("offers_trial")
        trial_price = cleaned_data.get("trial_price")
        lesson_price = cleaned_data.get("lesson_price")
        lesson_price_25 = cleaned_data.get("lesson_price_25")

        # If trial is offered, ensure trial_price is not negative
        if offers_trial and trial_price is not None and trial_price < Decimal("0.00"):
            self.add_error("trial_price", "Trial price cannot be negative.")

        # Negative checks
        if lesson_price is not None and lesson_price < Decimal("0.00"):
            self.add_error("lesson_price", "Lesson price cannot be negative.")

        if lesson_price_25 is not None and lesson_price_25 < Decimal("0.00"):
            self.add_error(
                "lesson_price_25", "25-minute lesson price cannot be negative."
            )

        # Booking pricing validation
        has_50m = lesson_price is not None and lesson_price > Decimal("0.00")
        has_25m = lesson_price_25 is not None and lesson_price_25 > Decimal("0.00")

        if has_50m:
            if lesson_price_25 is None:
                self.add_error(
                    "lesson_price_25",
                    "25-minute lesson price is required when booking is configured.",
                )
            elif lesson_price_25 == Decimal("0.00"):
                self.add_error(
                    "lesson_price_25",
                    "25-minute lesson price must be greater than zero.",
                )
            elif lesson_price_25 > lesson_price:
                self.add_error(
                    "lesson_price_25",
                    "25-minute lesson price cannot exceed the 50-minute lesson price.",
                )
        elif has_25m:
            if not lesson_price or lesson_price <= Decimal("0.00"):
                self.add_error(
                    "lesson_price",
                    "50-minute lesson price is required when booking is configured.",
                )

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.lesson_duration_minutes = TeacherProfile.LESSON_DURATION_STANDARD
        instance.trial_duration_minutes = TeacherProfile.TRIAL_DURATION
        if commit:
            instance.save()
        return instance


class GuestInquiryForm(forms.ModelForm):
    topic = forms.CharField(required=False)

    class Meta:
        model = GuestInquiry
        fields = ["name", "contact", "topic", "message"]
        error_messages = {
            "name": {"required": "Please enter your name."},
            "contact": {"required": "Please enter your email or messaging handle."},
            "message": {"required": "Please enter a message."},
        }

    def clean_topic(self):
        raw = (self.cleaned_data.get("topic") or "").strip()
        if not raw:
            return GuestInquiry.Topic.GENERAL
        label_map = {label.lower(): key for key, label in GuestInquiry.Topic.choices}
        normalized = label_map.get(raw.lower(), raw)
        valid_keys = {key for key, _ in GuestInquiry.Topic.choices}
        if normalized not in valid_keys:
            return GuestInquiry.Topic.GENERAL
        return normalized
