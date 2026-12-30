"""Backfill APIUsageLog.customer and seed default PlatformBudgetConfig + placeholder pricing rules."""
from datetime import date
from decimal import Decimal
from django.db import migrations


def backfill_and_seed(apps, schema_editor):
    APIUsageLog = apps.get_model("monitoring", "APIUsageLog")
    PlatformBudgetConfig = apps.get_model("monitoring", "PlatformBudgetConfig")
    ProviderPricing = apps.get_model("monitoring", "ProviderPricing")

    # 1. Backfill customer FK on existing APIUsageLog rows safely (no cost history modified).
    for row in APIUsageLog.objects.filter(customer__isnull=True).select_related("business").iterator():
        if row.business_id and row.business.owner_id:
            row.customer_id = row.business.owner_id
            row.save(update_fields=["customer"])

    # 2. Ensure singleton PlatformBudgetConfig exists (budgets blank = unrestricted until Admin configures).
    PlatformBudgetConfig.objects.get_or_create(
        pk=1,
        defaults={
            "warning_threshold_pct": 70,
            "critical_threshold_pct": 90,
            "hard_limit_enabled": True,
            "openai_emergency_disabled": False,
            "gemini_emergency_disabled": False,
            "usd_to_inr_rate": Decimal("84.0000"),
            "billing_timezone": "Asia/Kolkata",
        },
    )

    # 3. Seed clearly-marked placeholder pricing rows (0.000000 — never fabricated official rates!).
    seed_models = [
        ("openai", "gpt-4o-mini", "v1-placeholder"),
        ("gemini", "gemini-2.5-flash", "v1-placeholder"),
        ("gemini", "gemini-3.5-flash-lite", "v1-placeholder"),
    ]
    eff_date = date(2026, 1, 1)
    for prov, model, ver in seed_models:
        ProviderPricing.objects.get_or_create(
            provider=prov,
            model=model,
            version_label=ver,
            defaults={
                "input_price_per_million": Decimal("0.000000"),
                "output_price_per_million": Decimal("0.000000"),
                "cached_input_price_per_million": Decimal("0.000000"),
                "reasoning_price_per_million": Decimal("0.000000"),
                "search_price_per_unit": Decimal("0.000000"),
                "currency": "USD",
                "effective_from": eff_date,
                "is_active": True,
                "is_placeholder": True,
                "notes": (
                    "Placeholder unconfigured rate (USD). Admin must enter verified provider contract "
                    "pricing in Admin Portal -> AI Usage & Cost Management -> Pricing."
                ),
            },
        )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0006_alter_apiusagelog_options_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_and_seed, reverse_code=noop),
    ]
