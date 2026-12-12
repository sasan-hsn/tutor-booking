from django import forms
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)
from django.db.models import Q

from .models import User
from .utils import get_timezone_choices


class EmailNormalizationAndUniquenessMixin:
    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data.get("email", ""))
        if email:
            qs = User.objects.filter(
                Q(email__iexact=email) | Q(pending_email__iexact=email)
            )
            user_instance = getattr(self, "instance", None) or getattr(
                self, "user", None
            )
            if user_instance and user_instance.pk:
                qs = qs.exclude(pk=user_instance.pk)
            if qs.exists():
                raise forms.ValidationError("A user with that email already exists.")
        return email


def _configure_signup_form_fields(form):
    """Apply consistent widget classes, labels, and placeholders to signup forms."""
    form.fields["timezone"].choices = [(tz, tz) for tz in get_timezone_choices()]
    form.fields["username"].widget.attrs.update(
        {"placeholder": "e.g. sara_ahmadi — no spaces"}
    )
    form.fields["email"].widget.attrs.update({"placeholder": "name@example.com"})
    form.fields["password1"].widget.attrs.update({"placeholder": "Create a password"})
    form.fields["password2"].label = "Confirm password"
    form.fields["password2"].widget.attrs.update(
        {"placeholder": "Re-enter your password"}
    )
    for name, field in form.fields.items():
        widget_class = "form-select" if name == "timezone" else "form-control"
        field.widget.attrs.update({"class": widget_class})


class StudentSignUpForm(EmailNormalizationAndUniquenessMixin, UserCreationForm):
    email = forms.EmailField(required=True)
    timezone = forms.ChoiceField(choices=[], required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_signup_form_fields(self)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.role = User.Role.STUDENT
        tz = self.cleaned_data.get("timezone")
        if tz:
            instance.timezone = tz
        if commit:
            instance.save()
        return instance


class StyledAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, rate_limited=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.rate_limited = rate_limited
        self.fields["username"].widget.attrs.update(
            {"placeholder": "Enter your username"}
        )
        self.fields["password"].widget.attrs.update(
            {"placeholder": "Enter your password"}
        )
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control"})

    def clean(self):
        if self.rate_limited:
            return self.cleaned_data
        return super().clean()


class StyledPasswordResetForm(PasswordResetForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs.update({"placeholder": "name@example.com"})
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control"})


class StyledSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs.update(
            {"placeholder": "Create a new password"}
        )
        self.fields["new_password2"].label = "Confirm password"
        self.fields["new_password2"].widget.attrs.update(
            {"placeholder": "Re-enter your new password"}
        )
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control"})

    def save(self, commit=True):
        if not self.user.is_email_verified:
            self.user.is_email_verified = True
        return super().save(commit=commit)


class StudentProfileSettingsForm(EmailNormalizationAndUniquenessMixin, forms.Form):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=False)
    profile_picture = forms.ImageField(required=False)
    remove_avatar = forms.BooleanField(required=False, widget=forms.HiddenInput())
    timezone = forms.ChoiceField(choices=[], required=False)

    def __init__(self, *args, profile=None, user=None, **kwargs):
        self.profile = profile
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["timezone"].choices = [(tz, tz) for tz in get_timezone_choices()]
        if user:
            self.fields["first_name"].initial = user.first_name
            self.fields["last_name"].initial = user.last_name
            self.fields["email"].initial = user.email
            self.fields["timezone"].initial = user.timezone
        self.fields["first_name"].widget.attrs.update(
            {"class": "form-control", "placeholder": "First name"}
        )
        self.fields["last_name"].widget.attrs.update(
            {"class": "form-control", "placeholder": "Last name"}
        )
        self.fields["email"].widget.attrs.update({"class": "form-control"})
        self.fields["timezone"].widget.attrs.update({"class": "form-select"})
        self.fields["profile_picture"].widget.attrs.update(
            {"class": "form-control", "accept": "image/*"}
        )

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

        if self.user:
            if "first_name" in self.data:
                self.user.first_name = (
                    self.cleaned_data.get("first_name") or ""
                ).strip()
            if "last_name" in self.data:
                self.user.last_name = (self.cleaned_data.get("last_name") or "").strip()
            tz = self.cleaned_data.get("timezone")
            if tz:
                self.user.timezone = tz

        email = self.cleaned_data.get("email")
        email_changed = False
        if email and self.user:
            current_email = (self.user.email or "").strip().lower()
            if email != current_email:
                if (self.user.pending_email or "").strip().lower() != email:
                    self.user.pending_email = email
                    email_changed = True

        if self.user:
            self.user.save()

        return email_changed


class StyledPasswordChangeForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.pop("autofocus", None)
            field.widget.attrs.update({"class": "form-control"})


class TeacherSignUpForm(EmailNormalizationAndUniquenessMixin, UserCreationForm):
    email = forms.EmailField(required=True)
    timezone = forms.ChoiceField(choices=[], required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_signup_form_fields(self)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.role = User.Role.TEACHER
        tz = self.cleaned_data.get("timezone")
        if tz:
            instance.timezone = tz
        if commit:
            instance.save()
        return instance
