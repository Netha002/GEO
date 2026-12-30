"""Django settings for GEO Intelligence Platform."""
import os
from pathlib import Path
from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ENVIRONMENT = os.getenv("DJANGO_ENV", os.getenv("ENVIRONMENT", "development")).strip().lower()
_KNOWN_INSECURE_SECRETS = {
    "",
    "dev-only-insecure-secret-change-in-production",
    "change-me-to-a-long-random-secret-key",
    "insecure",
    "secret",
}

DEBUG = os.getenv(
    "DJANGO_DEBUG",
    "False" if ENVIRONMENT == "production" else "True",
).lower() in {"1", "true", "yes"}

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "").strip()

if ENVIRONMENT == "production" and DEBUG:
    raise ImproperlyConfigured("DJANGO_DEBUG must be False when DJANGO_ENV is 'production'.")

if not DEBUG or ENVIRONMENT == "production":
    if SECRET_KEY in _KNOWN_INSECURE_SECRETS or len(SECRET_KEY) < 32:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set to a unique random value of at least 32 characters when DEBUG is False or in production."
        )
elif not SECRET_KEY:
    SECRET_KEY = "dev-only-insecure-secret-change-in-production"

ALLOWED_HOSTS = [
    h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",") if h.strip()
]
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.getenv("CSRF_TRUSTED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django_celery_beat",
    # Local domain apps
    "apps.accounts.apps.AccountsConfig",
    "apps.businesses.apps.BusinessesConfig",
    "apps.prompts.apps.PromptsConfig",
    "apps.monitoring.apps.MonitoringConfig",
    "apps.dashboard.apps.DashboardConfig",
    "apps.reports.apps.ReportsConfig",
    "apps.subscriptions.apps.SubscriptionsConfig",
    "apps.admin_portal.apps.AdminPortalConfig",
    "apps.google_integrations.apps.GoogleIntegrationsConfig",
    "apps.growth.apps.GrowthConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.businesses.context_processors.active_businesses",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# Database: PostgreSQL by default; optional SQLite toggle for lightweight local testing
USE_SQLITE = os.getenv("USE_SQLITE_FOR_LOCAL", "False").lower() in {"1", "true", "yes"}

if USE_SQLITE:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
else:
    _pg_password = os.getenv("POSTGRES_PASSWORD", "geo_dev_password")
    if ENVIRONMENT == "production" and _pg_password in {
        "",
        "geo_dev_password",
        "change-me-strong-db-password",
    }:
        raise ImproperlyConfigured(
            "POSTGRES_PASSWORD must be set to a strong non-default value when DJANGO_ENV is 'production'."
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB", "geo_intelligence"),
            "USER": os.getenv("POSTGRES_USER", "geo_user"),
            "PASSWORD": _pg_password,
            "HOST": os.getenv("POSTGRES_HOST", "localhost"),
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "dashboard:overview"
LOGOUT_REDIRECT_URL = "accounts:login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIME_ZONE", "Asia/Kolkata")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Security hardening
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True

# Redis & Celery
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CACHE_URL = os.getenv("CACHE_URL", "").strip()
if CACHE_URL or (ENVIRONMENT == "production" and REDIS_URL):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": CACHE_URL or REDIS_URL,
            "KEY_PREFIX": "geo_cache",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "geo-local-cache",
        }
    }
RATE_LIMIT_ENABLED = os.getenv("RATE_LIMIT_ENABLED", "True").lower() in {"1", "true", "yes"}
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1

CELERY_BEAT_SCHEDULE = {
    "weekly-geo-monitoring-dispatch": {
        "task": "apps.monitoring.tasks.run_scheduled_weekly_monitoring",
        "schedule": crontab(minute=0, hour="*/1"),  # Checks due Daily / 3-Day / Weekly schedules hourly
    },
    "recover-stale-monitoring-executions": {
        "task": "apps.monitoring.tasks.recover_stale_monitoring_executions",
        "schedule": crontab(minute="*/15"),  # Recovers abandoned RUNNING executions and missing metrics
    },
    "monthly-geo-pdf-reports": {
        "task": "apps.reports.tasks.generate_scheduled_monthly_reports",
        "schedule": crontab(minute=30, hour=2, day_of_month=1),  # 1st of every month at 02:30
    },
    "retry-pending-report-emails": {
        "task": "apps.reports.tasks.retry_pending_report_emails",
        "schedule": crontab(minute=45, hour="*/2"),  # Outbox retry sweep for failed/unclaimed report emails
    },
    "reconcile-credit-periods-and-balances": {
        "task": "apps.monitoring.tasks.reconcile_credit_periods_and_balances",
        "schedule": crontab(minute=15, hour="*/1"),  # Hourly idempotent expiry, grants & abandoned reservation settlement
    },
    "sync-google-search-console-daily": {
        "task": "apps.google_integrations.tasks.sync_all_active_gsc_mappings",
        "schedule": crontab(minute=20, hour=4),  # Daily incremental GSC sync (zero AI credits consumed)
    },
    "sync-google-business-profile-daily": {
        "task": "apps.google_integrations.tasks.sync_all_active_gbp_mappings",
        "schedule": crontab(minute=40, hour=4),  # Daily read-only GBP sync (zero AI credits consumed)
    },
}

# AI Provider settings (keys strictly from environment variables)
AI_PROVIDER_MODE = os.getenv("AI_PROVIDER_MODE", "mock").lower()  # "live" or "mock"
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "").strip()
OPENAI_TIMEOUT_SECONDS = int(os.getenv("OPENAI_TIMEOUT_SECONDS", "60"))

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_BASE_URL = os.getenv("GEMINI_BASE_URL", "").strip()
GEMINI_TIMEOUT_SECONDS = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "60"))

# Google OAuth 2.0 Integrations (Search Console & Business Profile — credentials strictly from env or Admin encrypted store)
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
GOOGLE_TOKEN_ENCRYPTION_KEY = os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "").strip()
GOOGLE_OAUTH_REDIRECT_BASE_URL = os.getenv("GOOGLE_OAUTH_REDIRECT_BASE_URL", "").strip().rstrip("/")

MAX_MONITORING_RETRIES = int(os.getenv("MAX_MONITORING_RETRIES", "2"))
MONITORING_RATE_LIMIT_DELAY_SECONDS = float(os.getenv("MONITORING_RATE_LIMIT_DELAY_SECONDS", "1.0"))
CALCULATION_METHODOLOGY_VERSION = os.getenv("CALCULATION_METHODOLOGY_VERSION", "1.1.0")
OPENAI_REQUIRE_WEB_SEARCH = os.getenv("OPENAI_REQUIRE_WEB_SEARCH", "True").lower() in {"1", "true", "yes"}

# Email Delivery (configured exclusively via environment variables; no hardcoded SMTP credentials)
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
EMAIL_USE_SSL = os.getenv("EMAIL_USE_SSL", "False").lower() in {"1", "true", "yes"}
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "30"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "noreply@geointelligence.local")
SITE_BASE_URL = os.getenv("SITE_BASE_URL", "http://localhost:8000")

# Optional overrides for subscription tier limits (merged over apps.accounts.plans.DEFAULT_PLAN_LIMITS)
PLAN_LIMITS_OVERRIDES = {}
# Unassigned customers do NOT silently receive active paid-plan entitlements.
ALLOW_LEGACY_UNASSIGNED_FALLBACK = os.getenv("ALLOW_LEGACY_UNASSIGNED_FALLBACK", "False").lower() in {"1", "true", "yes"}

# Public onboarding defaults to Admin-reviewed Request Access + single-use activation links
PUBLIC_REGISTRATION_ENABLED = os.getenv("PUBLIC_REGISTRATION_ENABLED", "False").lower() in {"1", "true", "yes"}
ACCOUNT_ACTIVATION_TOKEN_HOURS = int(os.getenv("ACCOUNT_ACTIVATION_TOKEN_HOURS", "72"))
FORMS_URLFIELD_ASSUME_HTTPS = True

# Structured logging with secret redaction
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "redact_secrets": {
            "()": "config.logging_utils.SecretRedactionFilter",
        },
    },
    "formatters": {
        "structured": {
            "format": "[%(asctime)s] %(levelname)s %(name)s %(module)s:%(lineno)d | %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["redact_secrets"],
            "formatter": "structured",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "apps": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "integrations": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
