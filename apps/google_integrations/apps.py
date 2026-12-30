import os

from django.apps import AppConfig
from django.conf import settings
from django.core.checks import Error, Tags, Warning, register


@register(Tags.security)
def check_google_token_encryption_key(app_configs, **kwargs):
    """Verify GOOGLE_TOKEN_ENCRYPTION_KEY is configured consistently across web & Celery workers."""
    env_key = (
        os.getenv("GOOGLE_TOKEN_ENCRYPTION_KEY", "")
        or getattr(settings, "GOOGLE_TOKEN_ENCRYPTION_KEY", "")
        or ""
    ).strip()
    if env_key:
        return []

    environment = getattr(settings, "ENVIRONMENT", "development")
    if environment == "production":
        return [
            Error(
                "GOOGLE_TOKEN_ENCRYPTION_KEY is not set in production.",
                hint=(
                    "Generate a Fernet key and set GOOGLE_TOKEN_ENCRYPTION_KEY identically across "
                    "all web, Celery worker, and Celery beat processes."
                ),
                id="google_integrations.E001",
            )
        ]
    return [
        Warning(
            "GOOGLE_TOKEN_ENCRYPTION_KEY is unset; falling back to SECRET_KEY-derived Fernet key.",
            hint=(
                "Set a dedicated GOOGLE_TOKEN_ENCRYPTION_KEY identically across all web and worker "
                "processes before production deployment."
            ),
            id="google_integrations.W001",
        )
    ]


class GoogleIntegrationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.google_integrations"
    verbose_name = "Google Search Console & Business Profile Integrations"
