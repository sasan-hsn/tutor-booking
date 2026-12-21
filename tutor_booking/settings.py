import os
import sys
from decimal import Decimal
from pathlib import Path

import dj_database_url
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent


SECRET_KEY = os.getenv("SECRET_KEY", "django-insecure-dummy-key-for-ci-and-testing")

# Stable HMAC key for canonical-email TrialClaim deduplication (falls back to SECRET_KEY when unset)
TRIAL_CLAIM_HMAC_KEY = os.getenv("TRIAL_CLAIM_HMAC_KEY", "").strip()

# Trusted proxy settings for anti-spoofing client IP extraction in rate limiting.
# Defaults leave get_client_ip() backward-compatible; in production behind host Nginx/Cloudflare,
# configure RATE_LIMIT_TRUSTED_PROXY_COUNT (e.g. 1 or 2) or RATE_LIMIT_TRUST_CF_CONNECTING_IP=True.
_raw_trusted_proxy_count = os.getenv("RATE_LIMIT_TRUSTED_PROXY_COUNT", "").strip()
RATE_LIMIT_TRUSTED_PROXY_COUNT = (
    int(_raw_trusted_proxy_count) if _raw_trusted_proxy_count else None
)
RATE_LIMIT_TRUST_CF_CONNECTING_IP = os.getenv(
    "RATE_LIMIT_TRUST_CF_CONNECTING_IP", "False"
).strip().lower() in ("true", "1")

DEBUG = os.getenv("DEBUG", "False") == "True"

ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")

CSRF_TRUSTED_ORIGINS = [
    origin for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if origin
]

# Production error monitoring (Sentry)
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
SENTRY_ENVIRONMENT = os.getenv(
    "SENTRY_ENVIRONMENT", "production" if not DEBUG else "development"
)
SENTRY_RELEASE = os.getenv("SENTRY_RELEASE", None)
try:
    SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.0"))
except (ValueError, TypeError):
    SENTRY_TRACES_SAMPLE_RATE = 0.0

if SENTRY_DSN and "test" not in sys.argv:
    from .sentry import init_sentry

    init_sentry(
        dsn=SENTRY_DSN,
        environment=SENTRY_ENVIRONMENT,
        release=SENTRY_RELEASE,
        traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE,
        debug=DEBUG,
    )


# Application definition

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sitemaps",
    "channels",
    "anymail",
    # Local apps
    "accounts",
    "booking",
    "portfolio",
    "notifications",
    "chat",
    "wallet",
    "payments",
    "packages",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "tutor_booking.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "portfolio.context_processors.global_teacher_context",
                "notifications.context_processors.notification_context",
                "chat.context_processors.chat_context",
                "wallet.context_processors.student_wallet_context",
            ],
        },
    },
]

WSGI_APPLICATION = "tutor_booking.wsgi.application"
ASGI_APPLICATION = "tutor_booking.asgi.application"


# Database
# https://docs.djangoproject.com/en/6.0/ref/settings/#databases

DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
if not DATABASE_URL:
    raise ImproperlyConfigured(
        "DATABASE_URL or TEST_DATABASE_URL environment variable is required and must configure a PostgreSQL database. "
        "SQLite fallback is disabled."
    )

DATABASES = {
    "default": dj_database_url.config(
        default=DATABASE_URL,
        conn_max_age=600,
    )
}

if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured(
        f"PostgreSQL database engine is required (django.db.backends.postgresql), "
        f"but got {DATABASES['default']['ENGINE']}."
    )

# Password validation
# https://docs.djangoproject.com/en/6.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Fast password hasher for tests
if "test" in sys.argv:
    PASSWORD_HASHERS = [
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ]

# Password reset token expiry (24 hours)
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24

# Security settings behind Nginx reverse proxy
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
USE_X_FORWARDED_HOST = False

# Google OAuth 2.0 / OpenID Connect (Student Sign-Up & Login)
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
_raw_google_oauth_enabled = os.getenv("GOOGLE_OAUTH_ENABLED", "").strip().lower()
if _raw_google_oauth_enabled in ("false", "0", "no"):
    GOOGLE_OAUTH_ENABLED = False
else:
    GOOGLE_OAUTH_ENABLED = bool(GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET)

GOOGLE_OAUTH_IP_LIMIT = int(os.getenv("GOOGLE_OAUTH_IP_LIMIT", "20"))
GOOGLE_OAUTH_IP_WINDOW_SECONDS = int(os.getenv("GOOGLE_OAUTH_IP_WINDOW_SECONDS", "900"))

# Email configuration
# Site identity and URL for absolute links in emails and tasks
SITE_NAME = os.getenv("SITE_NAME", "English by Mary")
SITE_URL = os.getenv(
    "SITE_URL", "http://127.0.0.1:8000" if DEBUG else "https://englishbymary.com"
)

DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL", f"{SITE_NAME} <noreply@englishbymary.com>"
)
SERVER_EMAIL = DEFAULT_FROM_EMAIL

BREVO_API_KEY = os.getenv("BREVO_API_KEY", "")
ANYMAIL = {
    "BREVO_API_KEY": BREVO_API_KEY,
}

if DEBUG:
    default_email_backend = "django.core.mail.backends.console.EmailBackend"
elif BREVO_API_KEY:
    default_email_backend = "anymail.backends.brevo.EmailBackend"
else:
    default_email_backend = "django.core.mail.backends.smtp.EmailBackend"

EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", default_email_backend)

# SMTP fallback configuration (used if EMAIL_BACKEND is explicitly set to SMTP)
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", 587))
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True") == "True"
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")

# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/

LANGUAGE_CODE = "en-us"

TIME_ZONE = "UTC"

USE_I18N = True

USE_TZ = True

# Custom User Model
AUTH_USER_MODEL = "accounts.User"


# Celery configuration
default_redis_host = "127.0.0.1" if DEBUG else "redis"
CELERY_BROKER_URL = os.getenv(
    "CELERY_BROKER_URL", f"redis://{default_redis_host}:6379/0"
)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60

# Celery task execution mode (eager in automated tests or local dev fallback)
CELERY_TASK_ALWAYS_EAGER = os.getenv("CELERY_TASK_ALWAYS_EAGER", "").lower() in (
    "true",
    "1",
) or ("test" in sys.argv)
CELERY_TASK_EAGER_PROPAGATES = CELERY_TASK_ALWAYS_EAGER

# Cache configuration (Redis DB 1 for cache, isolated from Celery broker on DB 0)
REDIS_CACHE_URL = os.getenv("REDIS_CACHE_URL", f"redis://{default_redis_host}:6379/1")
REDIS_PROTOCOL = int(os.getenv("REDIS_PROTOCOL", "2"))

if "test" in sys.argv:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "tutor-booking-test-cache",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_CACHE_URL,
            "OPTIONS": {
                "protocol": REDIS_PROTOCOL,
            },
        }
    }

# Redis Channel Layer configuration (Redis DB 2 for channels, isolated from Celery DB 0 and Cache DB 1)
REDIS_CHANNEL_LAYER_URL = os.getenv(
    "REDIS_CHANNEL_LAYER_URL",
    os.getenv("REDIS_URL", f"redis://{default_redis_host}:6379/2"),
)

if "test" in sys.argv:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [
                    {
                        "address": REDIS_CHANNEL_LAYER_URL,
                        "protocol": REDIS_PROTOCOL,
                        "socket_timeout": None,
                        "socket_connect_timeout": 5,
                        "health_check_interval": 30,
                    }
                ],
            },
        },
    }

# Celery Beat schedule for periodic background tasks
CELERY_BEAT_SCHEDULE = {
    "send-lesson-reminders-every-5-minutes": {
        "task": "booking.tasks.send_lesson_reminders",
        "schedule": 300.0,
    },
    "expire-pending-bookings-every-15-minutes": {
        "task": "booking.tasks.expire_pending_bookings_task",
        "schedule": 900.0,
    },
    "send-teacher-daily-digest-hourly": {
        "task": "booking.tasks.send_daily_schedule_digests",
        "schedule": 3600.0,
    },
    "reconcile-wallet-balances-daily": {
        "task": "wallet.tasks.reconcile_wallet_balances_task",
        "schedule": crontab(hour=0, minute=0),
    },
    "expire-payout-tokens-hourly": {
        "task": "payments.tasks.expire_payout_tokens_task",
        "schedule": 3600.0,
    },
    "expire-orders-hourly": {
        "task": "payments.tasks.expire_orders_task",
        "schedule": 3600.0,
    },
    "payout-reminders-every-6-hours": {
        "task": "payments.tasks.payout_reminder_task",
        "schedule": 21600.0,
    },
    "auto-complete-lessons-hourly": {
        "task": "booking.tasks.auto_complete_lessons_task",
        "schedule": 3600.0,
    },
    "expire-disputes-hourly": {
        "task": "booking.tasks.expire_disputes_task",
        "schedule": 3600.0,
    },
    "dispute-warning-daily": {
        "task": "booking.tasks.dispute_warning_task",
        "schedule": 86400.0,
    },
    "activate-pending-tenant-accounts-hourly": {
        "task": "payments.tasks.activate_pending_tenant_accounts_task",
        "schedule": 3600.0,
    },
    "scan-finalized-bsc-blocks-every-60-seconds": {
        "task": "payments.tasks.scan_finalized_blocks_task",
        "schedule": 60.0,
    },
    "expire-packages-hourly": {
        "task": "packages.tasks.expire_packages_task",
        "schedule": 3600.0,
    },
    "package-expiry-warning-daily": {
        "task": "packages.tasks.package_expiry_warning_task",
        "schedule": 86400.0,
    },
    "forfeit-expired-packages-daily": {
        "task": "packages.tasks.forfeit_expired_packages_task",
        "schedule": 86400.0,
    },
    "prune-old-funnel-events-daily": {
        "task": "portfolio.tasks.prune_old_funnel_events_task",
        "schedule": 86400.0,
    },
}

TEACHER_DAILY_DIGEST_HOUR = int(os.getenv("TEACHER_DAILY_DIGEST_HOUR", "20"))


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.0/howto/static-files/

STATIC_URL = "static/"
STATICFILES_DIRS = [
    BASE_DIR / "static",
]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Static files storage configuration
# Cache-busting via content-hashed filenames in production
default_staticfiles_backend = (
    "django.contrib.staticfiles.storage.StaticFilesStorage"
    if DEBUG or ("test" in sys.argv)
    else "tutor_booking.storage.ResilientManifestStaticFilesStorage"
)

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": os.getenv(
            "STATICFILES_STORAGE_BACKEND", default_staticfiles_backend
        ),
    },
}

# Media files (user-uploaded content)
MEDIA_URL = "media/"
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", BASE_DIR / "media"))

# Financial & Payments Configuration
MIN_TOPUP_AMOUNT = Decimal(os.getenv("MIN_TOPUP_AMOUNT", "20.00"))
CANCELLATION_WINDOW_HOURS = int(os.getenv("CANCELLATION_WINDOW_HOURS", "24"))
AUTO_COMPLETE_HOURS = int(os.getenv("AUTO_COMPLETE_HOURS", "48"))
DISPUTE_WINDOW_HOURS = int(os.getenv("DISPUTE_WINDOW_HOURS", "48"))
DISPUTE_WINDOW_DAYS = int(os.getenv("DISPUTE_WINDOW_DAYS", "7"))
ORDER_EXPIRY_HOURS = int(os.getenv("ORDER_EXPIRY_HOURS", "24"))
ORDER_GRACE_HOURS = int(os.getenv("ORDER_GRACE_HOURS", "24"))
PACKAGE_BOOKING_HORIZON_DAYS = int(os.getenv("PACKAGE_BOOKING_HORIZON_DAYS", "7"))
PACKAGE_POST_EXPIRY_GRACE_DAYS = int(os.getenv("PACKAGE_POST_EXPIRY_GRACE_DAYS", "7"))
PACKAGE_EXPIRE_FORFEIT_DAYS = int(os.getenv("PACKAGE_EXPIRE_FORFEIT_DAYS", "30"))
PACKAGE_EXPIRY_WARNING_DAYS = int(os.getenv("PACKAGE_EXPIRY_WARNING_DAYS", "7"))
PAYOUT_CONFIRMATION_HOURS = int(os.getenv("PAYOUT_CONFIRMATION_HOURS", "24"))
PAYOUT_REMINDER_HOURS = int(os.getenv("PAYOUT_REMINDER_HOURS", "48"))
TERMS_CURRENT_VERSION = os.getenv("TERMS_CURRENT_VERSION", "2026.2")

# Automated BSC (BEP-20) USDT Deposit Verification Configuration (PR 6)
AUTO_CREDIT_ENABLED = os.getenv("AUTO_CREDIT_ENABLED", "False").strip().lower() in (
    "true",
    "1",
)
BSC_RPC_PRIMARY_URL = os.getenv("BSC_RPC_PRIMARY_URL", "").strip()
BSC_RPC_SECONDARY_URL = os.getenv("BSC_RPC_SECONDARY_URL", "").strip()
BSC_RPC_READ_FALLBACK_URL = os.getenv("BSC_RPC_READ_FALLBACK_URL", "").strip()
BSC_CHAIN_ID = int(os.getenv("BSC_CHAIN_ID") or "56")
BSC_USDT_CONTRACT_ADDRESS = (
    os.getenv("BSC_USDT_CONTRACT_ADDRESS")
    or "0x55d398326f99059fF775485246999027B3197955"
).strip()
BSC_USDT_DECIMALS = int(os.getenv("BSC_USDT_DECIMALS") or "18")
BSC_MIN_CONFIRMATIONS = int(os.getenv("BSC_MIN_CONFIRMATIONS") or "15")
BSC_RPC_TIMEOUT_SECONDS = float(os.getenv("BSC_RPC_TIMEOUT_SECONDS") or "8.0")
BSC_SCAN_CHUNK_SIZE = int(os.getenv("BSC_SCAN_CHUNK_SIZE") or "500")
BSC_SCAN_MIN_CHUNK_SIZE = int(os.getenv("BSC_SCAN_MIN_CHUNK_SIZE") or "10")
BSC_SCAN_MAX_DURATION_SECONDS = int(os.getenv("BSC_SCAN_MAX_DURATION_SECONDS") or "45")
BSC_SCAN_LEASE_SECONDS = int(os.getenv("BSC_SCAN_LEASE_SECONDS") or "90")
BSC_INITIAL_LOOKBACK_BLOCKS = int(os.getenv("BSC_INITIAL_LOOKBACK_BLOCKS") or "200")
BSC_SCAN_LAG_ALERT_MINUTES = int(os.getenv("BSC_SCAN_LAG_ALERT_MINUTES") or "15")
BSC_SCAN_FAILURE_ALERT_THRESHOLD = int(
    os.getenv("BSC_SCAN_FAILURE_ALERT_THRESHOLD") or "5"
)
DUST_THRESHOLD = Decimal(os.getenv("DUST_THRESHOLD") or "1.00")
CEILING_THRESHOLD = Decimal(os.getenv("CEILING_THRESHOLD") or "150.00")
TXID_SUBMISSION_MAX_DAYS = int(os.getenv("TXID_SUBMISSION_MAX_DAYS") or "7")
MAX_TXID_ATTEMPTS_PER_ORDER = int(os.getenv("MAX_TXID_ATTEMPTS_PER_ORDER") or "5")
TXID_MISSING_FAIL_MINUTES = int(os.getenv("TXID_MISSING_FAIL_MINUTES") or "10")
TXID_RPC_OUTAGE_ESCALATION_MINUTES = int(
    os.getenv("TXID_RPC_OUTAGE_ESCALATION_MINUTES") or "60"
)
UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES = int(
    os.getenv("UNASSERTED_DEPOSIT_ALERT_GRACE_MINUTES") or "10"
)

# Teacher Sign Up access gating and per-IP rate limiting (single-teacher safe default)
TEACHER_SIGNUP_ENABLED = os.getenv(
    "TEACHER_SIGNUP_ENABLED", "False"
).strip().lower() in (
    "true",
    "1",
)
TEACHER_SIGNUP_INVITE_CODE = os.getenv("TEACHER_SIGNUP_INVITE_CODE", "").strip()
TEACHER_SIGNUP_IP_LIMIT = int(os.getenv("TEACHER_SIGNUP_IP_LIMIT") or "5")
TEACHER_SIGNUP_IP_WINDOW_SECONDS = int(
    os.getenv("TEACHER_SIGNUP_IP_WINDOW_SECONDS") or "3600"
)
