from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views
from .forms import StyledPasswordResetForm, StyledSetPasswordForm


class DynamicSitePasswordResetView(auth_views.PasswordResetView):
    """Inject settings.SITE_NAME at request time instead of freezing it at URL import."""

    def form_valid(self, form):
        site_name = (
            getattr(settings, "SITE_NAME", "") or ""
        ).strip() or "Tutor Booking"
        self.extra_email_context = {
            **(self.extra_email_context or {}),
            "site_name": site_name,
        }
        return super().form_valid(form)


app_name = "accounts"
urlpatterns = [
    path("signup/", views.student_signup, name="student_signup"),
    path("login/", views.user_login, name="login"),
    path("logout/", views.user_logout, name="logout"),
    path("google/start/", views.google_oauth_start, name="google_oauth_start"),
    path("google/callback/", views.google_oauth_callback, name="google_oauth_callback"),
    path(
        "google/disconnect/",
        views.google_oauth_disconnect,
        name="google_oauth_disconnect",
    ),
    path("terms/accept/", views.accept_terms, name="accept_terms"),
    path("settings/", views.profile_settings, name="profile_settings"),
    path("settings/password/", views.change_password, name="change_password"),
    path("settings/deactivate/", views.deactivate_account, name="deactivate_account"),
    path("signup/teacher/", views.teacher_signup, name="teacher_signup"),
    path(
        "verify/resend/",
        views.resend_verification_email,
        name="resend_verification_email",
    ),
    path(
        "verification-status/",
        views.verification_status,
        name="verification_status",
    ),
    path("resend-verification/", views.resend_verification_email),
    path("verify-email/<str:token>/", views.verify_email, name="verify_email"),
    path("verify/<str:token>/", views.verify_email),
    path(
        "email-change/confirm/<str:token>/",
        views.confirm_email_change,
        name="confirm_email_change",
    ),
    path(
        "email-change/revoke/<str:token>/",
        views.revoke_email_change,
        name="revoke_email_change",
    ),
    path("email-change/cancel/", views.cancel_email_change, name="cancel_email_change"),
    path(
        "email-change/resend/",
        views.resend_email_change_email,
        name="resend_email_change_email",
    ),
    path(
        "password_reset/",
        DynamicSitePasswordResetView.as_view(
            template_name="accounts/password_reset_form.html",
            email_template_name="accounts/password_reset_email.txt",
            html_email_template_name="accounts/password_reset_email.html",
            subject_template_name="accounts/password_reset_subject.txt",
            success_url=reverse_lazy("accounts:password_reset_done"),
            form_class=StyledPasswordResetForm,
        ),
        name="password_reset",
    ),
    path(
        "password_reset/done/",
        auth_views.PasswordResetDoneView.as_view(
            template_name="accounts/password_reset_done.html",
        ),
        name="password_reset_done",
    ),
    path(
        "reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="accounts/password_reset_confirm.html",
            success_url=reverse_lazy("accounts:password_reset_complete"),
            form_class=StyledSetPasswordForm,
        ),
        name="password_reset_confirm",
    ),
    path(
        "reset/done/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="accounts/password_reset_complete.html",
        ),
        name="password_reset_complete",
    ),
]
