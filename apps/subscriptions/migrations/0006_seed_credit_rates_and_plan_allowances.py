"""Seed illustrative AI Answer Credit allowances and provider credit rates (flagged is_placeholder=True)."""
from datetime import date
from decimal import Decimal
from django.db import migrations


SAMPLE_PLAN_CREDITS = {
    "starter": 100,
    "growth": 1000,
    "agency": 5000,
}

SAMPLE_CREDIT_RATES = [
    ("openai", "gpt-4o-mini", "answer", "search_enabled", "v1-sample", Decimal("2.00"), "Illustrative OpenAI web-search answer credit rate. Verify before production."),
    ("openai", "gpt-4o-mini", "answer", "non_search", "v1-sample", Decimal("1.00"), "Illustrative OpenAI non-search answer credit rate. Verify before production."),
    ("gemini", "gemini-2.5-flash", "answer", "search_enabled", "v1-sample", Decimal("1.00"), "Illustrative Gemini grounded answer credit rate. Verify before production."),
    ("gemini", "gemini-2.5-flash", "answer", "non_search", "v1-sample", Decimal("1.00"), "Illustrative Gemini non-search answer credit rate. Verify before production."),
    ("gemini", "gemini-3.5-flash-lite", "answer", "search_enabled", "v1-sample", Decimal("1.00"), "Illustrative Gemini 3.5 Flash-Lite grounded answer credit rate. Verify before production."),
    ("openai", "gpt-4o-mini-mock", "answer", "search_enabled", "v1-sample-mock", Decimal("2.00"), "Illustrative mock OpenAI rate for local development & regression testing."),
    ("gemini", "gemini-2.5-flash-mock", "answer", "search_enabled", "v1-sample-mock", Decimal("1.00"), "Illustrative mock Gemini rate for local development & regression testing."),
]


def seed_credit_defaults(apps, schema_editor):
    SubscriptionPlan = apps.get_model("subscriptions", "SubscriptionPlan")
    ProviderCreditRate = apps.get_model("subscriptions", "ProviderCreditRate")

    for code, allowance in SAMPLE_PLAN_CREDITS.items():
        SubscriptionPlan.objects.filter(code=code, monthly_ai_answer_credits=0).update(
            monthly_ai_answer_credits=allowance
        )

    for provider, model, op_type, search_mode, version_label, credits, notes in SAMPLE_CREDIT_RATES:
        ProviderCreditRate.objects.get_or_create(
            provider=provider,
            model=model,
            operation_type=op_type,
            search_mode=search_mode,
            version_label=version_label,
            defaults={
                "credits_per_unit": credits,
                "effective_from": date(2026, 1, 1),
                "is_active": True,
                "is_placeholder": True,
                "notes": notes,
            },
        )


def noop_reverse(apps, schema_editor):
    # Preserve admin-configured credit rates and plan allowances on rollback.
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("subscriptions", "0005_subscriptionplan_monthly_ai_answer_credits_and_more"),
    ]

    operations = [
        migrations.RunPython(seed_credit_defaults, noop_reverse),
    ]
