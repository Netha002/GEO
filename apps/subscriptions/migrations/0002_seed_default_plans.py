from decimal import Decimal
from django.db import migrations


def seed_default_plans(apps, schema_editor):
    SubscriptionPlan = apps.get_model("subscriptions", "SubscriptionPlan")
    defaults = [
        {
            "code": "starter",
            "name": "Starter",
            "description": "Entry plan for a single business with weekly AI visibility monitoring and monthly GEO reporting.",
            "monthly_price": Decimal("1999.00"),
            "annual_price": Decimal("19990.00"),
            "max_businesses": 1,
            "max_questions_per_business": 10,
            "allowed_platforms": ["openai", "gemini"],
            "monitoring_frequency_days": 7,
            "monthly_execution_limit": 100,
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
            "display_order": 1,
        },
        {
            "code": "growth",
            "name": "Growth",
            "description": "Growing brands and clinics monitoring up to 5 businesses every 3 days with historical analytics.",
            "monthly_price": Decimal("4999.00"),
            "annual_price": Decimal("49990.00"),
            "max_businesses": 5,
            "max_questions_per_business": 30,
            "allowed_platforms": ["openai", "gemini"],
            "monitoring_frequency_days": 3,
            "monthly_execution_limit": 1000,
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
            "display_order": 2,
        },
        {
            "code": "agency",
            "name": "Agency",
            "description": "Multi-client agency plan with daily monitoring, advanced competitor analytics, and monthly PDF reports.",
            "monthly_price": Decimal("14999.00"),
            "annual_price": Decimal("149990.00"),
            "max_businesses": 20,
            "max_questions_per_business": 100,
            "allowed_platforms": ["openai", "gemini"],
            "monitoring_frequency_days": 1,
            "monthly_execution_limit": 5000,
            "historical_data_access": True,
            "competitor_analytics_enabled": True,
            "monthly_pdf_reports": True,
            "is_active": True,
            "display_order": 3,
        },
    ]
    for cfg in defaults:
        SubscriptionPlan.objects.get_or_create(code=cfg["code"], defaults=cfg)


class Migration(migrations.Migration):
    dependencies = [
        ("subscriptions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_default_plans, migrations.RunPython.noop),
    ]
