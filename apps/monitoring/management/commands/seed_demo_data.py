"""Management command to populate clearly labeled demonstration data for local development."""
from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor
from apps.monitoring.models import MonitoringRun, MonitoringSchedule
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    iso_week_key,
    run_monitoring_synchronously,
)
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.prompts.services.question_generator import generate_template_questions
from apps.reports.services.pdf_generator import generate_monthly_pdf_report
from apps.subscriptions.models import CustomerSubscription, SubscriptionPlan
from apps.subscriptions.services import assign_subscription

User = get_user_model()


class Command(BaseCommand):
    help = "Seed local development database with clearly labeled sample GEO monitoring data (Hyderabad Hospital)."

    def handle(self, *args, **options) -> None:
        env = str(getattr(settings, "ENVIRONMENT", "") or "").strip().lower()
        if env == "production" or not settings.DEBUG:
            raise CommandError(
                "seed_demo_data is disabled in production or when DEBUG is False "
                "to prevent creating fixed demonstration credentials."
            )

        fixture_path = Path(settings.BASE_DIR) / "fixtures" / "demo_hospital_hyderabad.json"
        data = json.loads(fixture_path.read_text(encoding="utf-8"))

        user, created = User.objects.get_or_create(
            username="demo",
            defaults={
                "email": "demo@geointelligence.local",
                "first_name": "Aarav",
                "last_name": "Reddy",
            },
        )
        if created:
            user.set_password("DemoPass123!")
            user.save()
            user.profile.company_name = "Deccan Healthcare Group (Demo)"
            user.profile.plan_tier = "growth"
            user.profile.save()
            self.stdout.write(self.style.SUCCESS("Created demo account: demo / DemoPass123!"))

        # Ensure demo customer has an explicit active subscription (unassigned customers get no silent paid access)
        if not user.subscriptions.filter(is_current=True).exists():
            growth_plan, _ = SubscriptionPlan.objects.get_or_create(
                code="growth",
                defaults={
                    "name": "Growth",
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
                },
            )
            today = timezone.localdate()
            assign_subscription(
                customer=user,
                plan=growth_plan,
                billing_cycle=CustomerSubscription.CYCLE_MONTHLY,
                subscription_amount=Decimal("0.00"),
                start_date=today,
                expiry_date=today + timedelta(days=365),
                payment_status=CustomerSubscription.PAY_PAID,
                payment_method=CustomerSubscription.METHOD_OTHER,
                admin_remarks="Explicit demo environment subscription seeded by seed_demo_data.",
            )

        b_data = data["business"]
        business, _ = Business.objects.get_or_create(
            owner=user,
            name=b_data["name"],
            defaults={
                "website_url": b_data["website_url"],
                "category": b_data["category"],
                "description": b_data["description"],
                "country": b_data["country"],
                "state": b_data["state"],
                "city": b_data["city"],
                "contact_email": b_data["contact_email"],
                "is_demo_data": True,
            },
        )

        for svc in b_data["services"]:
            BusinessService.objects.get_or_create(business=business, name=svc)

        for alias in b_data["aliases"]:
            BrandAlias.objects.get_or_create(business=business, alias_name=alias)

        for comp in data["competitors"]:
            Competitor.objects.get_or_create(
                business=business,
                name=comp["name"],
                defaults={
                    "website_url": comp["website_url"],
                    "category": comp["category"],
                    "location": comp["location"],
                    "alternative_names": comp["aliases"],
                },
            )

        # Generate and approve 12 benchmark questions
        if not business.geo_prompts.exists():
            generated = generate_template_questions(
                business_category=business.category,
                city=business.city,
                state=business.state,
                country=business.country,
                services=b_data["services"],
                target_count=12,
            )
            GeoPrompt.objects.bulk_create(
                [
                    GeoPrompt(
                        business=business,
                        question_text=q.text,
                        category=q.category,
                        source=q.source,
                        is_active=True,
                        display_order=idx,
                    )
                    for idx, q in enumerate(generated, start=1)
                ]
            )
            PromptSetVersion.create_approved_snapshot(
                business=business,
                user=user,
                label="v1 Hyderabad Cardiology & Multispeciality Benchmark (Demo)",
                notes="Initial 12-question approved benchmark set.",
            )

        MonitoringSchedule.objects.get_or_create(
            business=business,
            defaults={
                "is_enabled": True,
                "frequency_days": 7,
                "preferred_weekday": 0,
                "run_hour_utc": 3,
                "enabled_platforms": ["openai", "gemini"],
            },
        )

        # Seed 4 historical weekly monitoring runs using mock provider (zero API spend)
        if not business.monitoring_runs.exists():
            now = timezone.now()
            for weeks_ago in (3, 2, 1, 0):
                run_dt = now - timedelta(weeks=weeks_ago)
                run = create_monitoring_run(
                    business=business,
                    triggered_by=user,
                    trigger_type=MonitoringRun.TRIGGER_SCHEDULED,
                    platforms=["openai", "gemini"],
                    period_key=iso_week_key(run_dt),
                    started_at=run_dt,
                    is_demo_data=True,
                    notes=f"Demonstration historical run ({weeks_ago}w ago)",
                )
                run_monitoring_synchronously(run, provider_mode="mock", run_seed=f"demo-week-{4 - weeks_ago}")
            self.stdout.write(self.style.SUCCESS("Seeded 4 weekly historical monitoring runs (Mock Demo Mode)."))

            # Generate sample monthly PDF report for current month
            today = timezone.localdate()
            try:
                generate_monthly_pdf_report(business, today.year, today.month, generated_by=user)
                self.stdout.write(self.style.SUCCESS("Generated sample Monthly PDF Report."))
            except Exception as exc:
                self.stdout.write(self.style.WARNING(f"Skipped PDF generation during seed: {exc}"))

        self.stdout.write(self.style.SUCCESS("Demo data seeding complete."))
