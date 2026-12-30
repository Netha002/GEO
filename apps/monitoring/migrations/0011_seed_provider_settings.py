"""Seed initial AI provider activation defaults: Google Gemini ENABLED, OpenAI DISABLED."""
from django.db import migrations


def seed_provider_settings(apps, schema_editor):
    AIProviderSetting = apps.get_model("monitoring", "AIProviderSetting")
    AIProviderSetting.objects.get_or_create(
        provider="gemini",
        defaults={
            "is_enabled": True,
            "notes": "Initial commercial launch provider (Google Gemini enabled by default).",
        },
    )
    AIProviderSetting.objects.get_or_create(
        provider="openai",
        defaults={
            "is_enabled": False,
            "notes": "Kept fully integrated but disabled for initial Gemini-only launch. Enable via Admin Portal after adding OPENAI_API_KEY and commercial rates.",
        },
    )


def noop_reverse(apps, schema_editor):
    # Preserve Admin-configured provider availability state on rollback.
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0010_aiprovidersetting"),
    ]

    operations = [
        migrations.RunPython(seed_provider_settings, noop_reverse),
    ]
