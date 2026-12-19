import logging
import smtplib

import requests
from anymail.exceptions import AnymailAPIError
from celery import shared_task
from django.contrib.auth import get_user_model

from . import emails
from .models import SocialAccount

logger = logging.getLogger(__name__)
User = get_user_model()

TRANSIENT_EMAIL_ERRORS = (
    smtplib.SMTPException,
    ConnectionError,
    TimeoutError,
    OSError,
    requests.exceptions.RequestException,
    AnymailAPIError,
)


def is_transient_email_error(exc: Exception) -> bool:
    """Determine whether an email sending exception is temporary and safe to retry."""
    if isinstance(exc, AnymailAPIError):
        return getattr(exc, "status_code", None) in (429, 500, 502, 503, 504)
    if isinstance(exc, TRANSIENT_EMAIL_ERRORS):
        return True
    return False


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
)
def send_verification_email_task(self, user_id: int, next_url: str | None = None):
    """Deliver verification email to newly registered or unverified user."""
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        logger.warning("User #%s not found; skipping verification email task.", user_id)
        return

    if user.is_email_verified:
        logger.info(
            "User #%s is already verified; skipping verification email task.", user_id
        )
        return

    try:
        emails.send_verification_email(user, next_url=next_url)
    except Exception as exc:
        if is_transient_email_error(exc):
            logger.exception(
                "Transient error sending verification email to user #%s. Retrying...",
                user_id,
            )
            raise self.retry(exc=exc)
        logger.exception(
            "Non-transient error sending verification email to user #%s.", user_id
        )
        raise


def safe_send_verification_email(user_id: int, next_url: str | None = None):
    """Safely enqueue verification email task without crashing caller on broker error."""
    try:
        send_verification_email_task.delay(user_id, next_url=next_url)
    except Exception:
        logger.exception(
            "Failed to enqueue email verification task for user #%s", user_id
        )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
)
def send_email_change_emails_task(self, user_id: int):
    """Deliver confirmation email to pending address and security advisory to current address."""
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        logger.warning("User #%s not found; skipping email change tasks.", user_id)
        return

    if not user.pending_email:
        logger.info(
            "User #%s has no pending_email; skipping email change tasks.", user_id
        )
        return

    try:
        emails.send_email_change_confirmation_email(user)
        emails.send_email_change_advisory_email(user)
    except Exception as exc:
        if is_transient_email_error(exc):
            logger.exception(
                "Transient error sending email change emails for user #%s. Retrying...",
                user_id,
            )
            raise self.retry(exc=exc)
        logger.exception(
            "Non-transient error sending email change emails for user #%s.", user_id
        )
        raise


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
)
def send_email_change_confirmation_email_task(self, user_id: int):
    """Deliver confirmation email to pending address on resend."""
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        logger.warning("User #%s not found; skipping confirmation email task.", user_id)
        return

    if not user.pending_email:
        logger.info(
            "User #%s has no pending_email; skipping confirmation email task.", user_id
        )
        return

    try:
        emails.send_email_change_confirmation_email(user)
    except Exception as exc:
        if is_transient_email_error(exc):
            logger.exception(
                "Transient error resending confirmation email for user #%s. Retrying...",
                user_id,
            )
            raise self.retry(exc=exc)
        logger.exception(
            "Non-transient error resending confirmation email for user #%s.", user_id
        )
        raise


def safe_send_email_change_emails(user_id: int):
    """Safely enqueue email change confirmation and advisory tasks without crashing caller."""
    try:
        send_email_change_emails_task.delay(user_id)
    except Exception:
        logger.exception("Failed to enqueue email change tasks for user #%s", user_id)


def safe_send_email_change_confirmation_email(user_id: int):
    """Safely enqueue email change confirmation task without crashing caller."""
    try:
        send_email_change_confirmation_email_task.delay(user_id)
    except Exception:
        logger.exception(
            "Failed to enqueue email change confirmation task for user #%s", user_id
        )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    retry_backoff=True,
)
def send_google_only_password_reset_notice_email_task(self, user_id: int):
    """Deliver informational notice when an active Google-Only Account requests password reset."""
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        logger.warning(
            "User #%s not found; skipping Google-only reset notice task.", user_id
        )
        return

    if (
        not user.is_active
        or user.role != user.Role.STUDENT
        or user.has_usable_password()
        or not user.email
    ):
        logger.info(
            "User #%s is ineligible for Google-only reset notice; skipping.", user_id
        )
        return

    has_google_link = SocialAccount.objects.filter(
        user=user,
        provider=SocialAccount.Provider.GOOGLE,
    ).exists()
    if not has_google_link:
        logger.info(
            "User #%s has no linked Google account; skipping reset notice.", user_id
        )
        return

    try:
        emails.send_google_only_password_reset_notice_email(user)
    except Exception as exc:
        if is_transient_email_error(exc):
            logger.exception(
                "Transient error sending Google-only reset notice to user #%s. Retrying...",
                user_id,
            )
            raise self.retry(exc=exc)
        logger.exception(
            "Non-transient error sending Google-only reset notice to user #%s.", user_id
        )
        raise


def safe_send_google_only_password_reset_notice_email(user_id: int):
    """Safely enqueue Google-only password reset notice task without crashing caller."""
    try:
        send_google_only_password_reset_notice_email_task.delay(user_id)
    except Exception:
        logger.exception(
            "Failed to enqueue Google-only password reset notice task for user #%s",
            user_id,
        )
