import unicodedata

from django import forms
from django.contrib import auth
from django.contrib.auth import password_validation
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.views.decorators.debug import sensitive_variables

from .models import SocialAccount, User
from .tasks import safe_send_google_only_password_reset_notice_email
from .utils import (
    generate_unique_student_username,
    get_canonical_timezone_choices,
    get_timezone_choices,
    is_disposable_email_domain,
    normalize_timezone_name,
    resolve_login_username,
)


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


class NormalizedTimezoneSelect(forms.Select):
    """Select widget that normalizes legacy IANA alias values on re-render."""

    def format_value(self, value):
        if isinstance(value, str) and value:
            value = normalize_timezone_name(value)
        return super().format_value(value)


class NormalizedTimezoneChoiceField(forms.ChoiceField):
    """ChoiceField that normalizes legacy IANA aliases and falls back safely to UTC."""

    widget = NormalizedTimezoneSelect

    def to_python(self, value):
        return normalize_timezone_name(value)

    def valid_value(self, value):
        return value == normalize_timezone_name(value) and super().valid_value(value)


_SIGNUP_FIELD_CONFIGS = {
    "first_name": {
        "label": "First name",
        "attrs": {
            "placeholder": "First name",
            "autocomplete": "given-name",
            "autofocus": True,
        },
    },
    "last_name": {
        "label": "Last name (optional)",
        "attrs": {
            "placeholder": "Last name (optional)",
            "autocomplete": "family-name",
        },
    },
    "username": {"attrs": {"placeholder": "e.g. sara_ahmadi — no spaces"}},
    "email": {"attrs": {"placeholder": "name@example.com", "autocomplete": "email"}},
    "password1": {"attrs": {"placeholder": "Create a password"}},
    "password2": {
        "label": "Confirm password",
        "attrs": {"placeholder": "Re-enter your password"},
    },
}


def _configure_signup_form_fields(form, timezone_choices_fn=get_timezone_choices):
    """Apply consistent widget classes, labels, and placeholders to signup forms."""
    for name, field in form.fields.items():
        if name == "timezone":
            field.choices = [(tz, tz) for tz in timezone_choices_fn()]
            field.widget.attrs.update({"class": "form-select"})
            continue

        config = _SIGNUP_FIELD_CONFIGS.get(name, {})
        if "label" in config:
            field.label = config["label"]
        if "attrs" in config:
            field.widget.attrs.update(config["attrs"])
        field.widget.attrs.update({"class": "form-control"})


class StudentSignUpForm(EmailNormalizationAndUniquenessMixin, forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=True)
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    timezone = NormalizedTimezoneChoiceField(choices=[], required=False)

    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "timezone")

    field_order = ("first_name", "last_name", "email", "password1", "timezone")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_signup_form_fields(
            self, timezone_choices_fn=get_canonical_timezone_choices
        )

    def clean_first_name(self):
        first_name = (self.cleaned_data.get("first_name") or "").strip()
        if not first_name:
            raise forms.ValidationError("Please enter your first name.")
        return first_name

    def clean_last_name(self):
        return (self.cleaned_data.get("last_name") or "").strip()

    def clean_email(self):
        email = super().clean_email()
        if email and is_disposable_email_domain(email):
            raise forms.ValidationError(
                "Disposable or temporary email addresses are not allowed. Please use a permanent email address."
            )
        return email

    def _post_clean(self):
        super()._post_clean()
        password1 = self.cleaned_data.get("password1")
        if password1:
            try:
                password_validation.validate_password(password1, self.instance)
            except forms.ValidationError as error:
                self.add_error("password1", error)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.role = User.Role.STUDENT
        tz = self.cleaned_data.get("timezone")
        if tz:
            instance.timezone = tz
        if not instance.username:
            instance.username = generate_unique_student_username(
                first_name=self.cleaned_data.get("first_name", ""),
                last_name=self.cleaned_data.get("last_name", ""),
                email=self.cleaned_data.get("email", ""),
            )
        instance.set_password(self.cleaned_data["password1"])
        if commit:
            instance.save()
        return instance


class StyledAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, rate_limited=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.rate_limited = rate_limited
        self.fields["username"].label = "Email or Username"
        self.fields["username"].max_length = 254
        self.fields["username"].widget.attrs.update(
            {
                "placeholder": "Enter your email or username",
                "autocomplete": "username",
                "maxlength": 254,
            }
        )
        self.fields["password"].widget.attrs.update(
            {"placeholder": "Enter your password"}
        )
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control"})

    def get_invalid_login_error(self):
        return forms.ValidationError(
            self.error_messages["invalid_login"],
            code="invalid_login",
            params={"username": "email or username"},
        )

    @sensitive_variables()
    def clean(self):
        if self.rate_limited:
            return self.cleaned_data
        identifier = (self.cleaned_data.get("username") or "").strip()
        password = self.cleaned_data.get("password")
        if identifier and password:
            auth_username = resolve_login_username(identifier)
            self.user_cache = auth.authenticate(
                self.request, username=auth_username, password=password
            )
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)
        return self.cleaned_data


class StyledPasswordResetForm(PasswordResetForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs.update({"placeholder": "name@example.com"})
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control"})

    def save(
        self,
        domain_override=None,
        subject_template_name="registration/password_reset_subject.txt",
        email_template_name="registration/password_reset_email.html",
        use_https=False,
        token_generator=default_token_generator,
        from_email=None,
        request=None,
        html_email_template_name=None,
        extra_email_context=None,
    ):
        super().save(
            domain_override=domain_override,
            subject_template_name=subject_template_name,
            email_template_name=email_template_name,
            use_https=use_https,
            token_generator=token_generator,
            from_email=from_email,
            request=request,
            html_email_template_name=html_email_template_name,
            extra_email_context=extra_email_context,
        )

        email = self.cleaned_data["email"]
        normalized_email = unicodedata.normalize("NFKC", email).casefold()
        email_field_name = User.get_email_field_name()
        google_linked_subquery = SocialAccount.objects.filter(
            user=OuterRef("pk"),
            provider=SocialAccount.Provider.GOOGLE,
        )
        candidates = User.objects.filter(
            **{
                f"{email_field_name}__iexact": email,
                "is_active": True,
                "role": User.Role.STUDENT,
            }
        ).filter(Exists(google_linked_subquery))

        for user in candidates:
            user_email = getattr(user, email_field_name) or ""
            if (
                not user.has_usable_password()
                and unicodedata.normalize("NFKC", user_email).casefold()
                == normalized_email
            ):
                user_id = user.pk
                transaction.on_commit(
                    lambda uid=user_id: safe_send_google_only_password_reset_notice_email(
                        uid
                    )
                )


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


class StyledAccountSetPasswordForm(SetPasswordForm):
    """Set-password form for Account Settings (no auto email verification or autofocus)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_password1"].widget.attrs.update(
            {"placeholder": "Create a password"}
        )
        self.fields["new_password2"].label = "Confirm New Password"
        self.fields["new_password2"].widget.attrs.update(
            {"placeholder": "Re-enter your password"}
        )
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
