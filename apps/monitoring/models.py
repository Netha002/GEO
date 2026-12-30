"""Historical AI visibility monitoring models, responses, citations, mentions, weekly metrics, and API logs."""
from __future__ import annotations

import uuid
from datetime import timedelta, timezone as dt_timezone
from decimal import Decimal
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.businesses.models import Business, Competitor
from apps.prompts.models import GeoPrompt, PromptSetVersion


class MonitoringSchedule(models.Model):
    """Per-business automated weekly monitoring schedule."""

    WEEKDAY_CHOICES = [
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    ]
    LOCAL_HOUR_CHOICES = [
        (6, "Early Morning (6:00 AM)"),
        (9, "Morning (9:00 AM)"),
        (14, "Afternoon (2:00 PM)"),
        (19, "Evening (7:00 PM)"),
    ]

    business = models.OneToOneField(Business, on_delete=models.CASCADE, related_name="monitoring_schedule")
    is_enabled = models.BooleanField(default=True)
    frequency_days = models.PositiveIntegerField(default=7)
    preferred_weekday = models.PositiveSmallIntegerField(choices=WEEKDAY_CHOICES, default=0)
    run_hour_utc = models.PositiveSmallIntegerField(default=3)
    preferred_local_hour = models.PositiveSmallIntegerField(default=6)
    schedule_timezone = models.CharField(max_length=64, blank=True, default="")
    enabled_platforms = models.JSONField(default=list)
    next_run_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitoring_schedule"

    @property
    def effective_timezone(self) -> str:
        if self.schedule_timezone:
            return self.schedule_timezone
        profile = getattr(getattr(self.business, "owner", None), "profile", None)
        if profile and profile.timezone_name:
            return profile.timezone_name
        return getattr(settings, "TIME_ZONE", "Asia/Kolkata") or "UTC"

    def save(self, *args, **kwargs) -> None:
        if not self.enabled_platforms:
            self.enabled_platforms = ["gemini"]
        if self.is_enabled and not self.next_run_at:
            self.next_run_at = self.compute_next_run()
        super().save(*args, **kwargs)

    def compute_next_run(self, from_dt=None):
        """Compute the next scheduled execution timestamp in UTC.

        - When `schedule_timezone` is configured, computes the candidate wall-clock time in
          that IANA timezone (`preferred_local_hour`) using DST-safe ZoneInfo conversion, then
          converts to UTC for Celery Beat dispatch.
        - When `schedule_timezone` is blank (legacy schedules/tests), preserves exact UTC
          `run_hour_utc` behavior.
        """
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        base_utc = (from_dt or timezone.now()).astimezone(dt_timezone.utc)
        freq = max(1, int(self.frequency_days or 7))

        if self.schedule_timezone:
            try:
                tz = ZoneInfo(self.schedule_timezone)
            except (ZoneInfoNotFoundError, KeyError, ValueError):
                tz = ZoneInfo("UTC")
            local_base = base_utc.astimezone(tz)
            local_hour = max(0, min(23, int(self.preferred_local_hour if self.preferred_local_hour is not None else 6)))

            def _resolve_local_slot(d):
                cand = _dt(d.year, d.month, d.day, local_hour, 0, 0, tzinfo=tz, fold=0)
                utc_dt = cand.astimezone(dt_timezone.utc)
                roundtrip = utc_dt.astimezone(tz)
                # Handle non-existent spring-forward DST gap hour cleanly (advance to first valid post-gap hour)
                if roundtrip.date() == d and roundtrip.hour != local_hour:
                    return utc_dt
                return utc_dt

            if freq == 7:
                days_ahead = (self.preferred_weekday - local_base.weekday()) % 7
                target_date = (local_base + timedelta(days=days_ahead)).date()
                cand_utc = _resolve_local_slot(target_date)
                while cand_utc <= base_utc:
                    target_date = target_date + timedelta(days=7)
                    cand_utc = _resolve_local_slot(target_date)
            else:
                target_date = local_base.date()
                cand_utc = _resolve_local_slot(target_date)
                while cand_utc <= base_utc:
                    target_date = target_date + timedelta(days=freq)
                    cand_utc = _resolve_local_slot(target_date)
            return cand_utc

        if freq == 7:
            days_ahead = (self.preferred_weekday - base_utc.weekday()) % 7
            candidate = (base_utc + timedelta(days=days_ahead)).replace(
                hour=self.run_hour_utc, minute=0, second=0, microsecond=0
            )
            while candidate <= base_utc:
                candidate += timedelta(days=7)
            return candidate

        candidate = base_utc.replace(hour=self.run_hour_utc, minute=0, second=0, microsecond=0)
        while candidate <= base_utc:
            candidate += timedelta(days=freq)
        return candidate

    def __str__(self) -> str:
        return f"Schedule for {self.business.name} ({'Active' if self.is_enabled else 'Paused'})"


class MonitoringRun(models.Model):
    """Immutable historical monitoring run representing one full benchmark sweep."""

    TRIGGER_MANUAL = "manual"
    TRIGGER_SCHEDULED = "scheduled"
    TRIGGER_CHOICES = [
        (TRIGGER_MANUAL, "Manual"),
        (TRIGGER_SCHEDULED, "Scheduled"),
    ]

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_COMPLETED = "completed"
    STATUS_PARTIAL = "partial"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_PARTIAL, "Completed with Partial Failures"),
        (STATUS_FAILED, "Failed"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="monitoring_runs")
    prompt_set_version = models.ForeignKey(
        PromptSetVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="monitoring_runs",
    )
    trigger_type = models.CharField(max_length=20, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    period_key = models.CharField(
        max_length=32,
        blank=True,
        help_text="Frequency-aware scheduled occurrence key (e.g. D-2026-12-22, P3D-2026-12-22T03, 2026-W52).",
    )
    planned_executions = models.PositiveIntegerField(default=0)
    completed_executions = models.PositiveIntegerField(default=0)
    failed_executions = models.PositiveIntegerField(default=0)
    # Persisted per-run AI usage & estimated provider cost summary (USD accounting currency)
    openai_token_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    gemini_token_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    openai_search_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    gemini_search_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    openai_total_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    gemini_total_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    total_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    total_input_tokens = models.PositiveIntegerField(default=0)
    total_output_tokens = models.PositiveIntegerField(default=0)
    total_search_actions = models.PositiveIntegerField(default=0)
    total_api_requests = models.PositiveIntegerField(default=0)
    failed_api_requests = models.PositiveIntegerField(default=0)
    retry_attempts_count = models.PositiveIntegerField(default=0)
    estimated_max_cost_usd = models.DecimalField(
        max_digits=14,
        decimal_places=8,
        null=True,
        blank=True,
        help_text="Pre-execution maximum estimate only (never substituted for calculated run cost).",
    )
    cost_calculated_at = models.DateTimeField(null=True, blank=True)
    # Customer-facing AI Answer Credit summary (kept strictly separate from internal USD costs)
    credit_subscription = models.ForeignKey(
        "subscriptions.CustomerSubscription",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_monitoring_runs",
    )
    credits_reserved = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    credits_consumed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    credits_released = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    is_mock = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True when this run was executed in mock/simulated provider mode.",
    )
    is_demo_data = models.BooleanField(default=False)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triggered_runs",
    )
    notes = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "monitoring_run"
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "period_key"],
                condition=Q(trigger_type="scheduled") & ~Q(period_key=""),
                name="uniq_scheduled_run_per_business_period",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "-started_at"], name="monitoring__busines_run_idx"),
            models.Index(fields=["business", "status"], name="monitoring__busines_st_idx"),
        ]

    @property
    def progress_percent(self) -> int:
        if not self.planned_executions:
            return 0
        done = self.completed_executions + self.failed_executions
        return min(100, int(round((done / self.planned_executions) * 100)))

    def __str__(self) -> str:
        return f"Run #{self.id} - {self.business.name} ({self.status})"


class ProviderExecution(models.Model):
    """Individual question x AI platform API execution record (never overwritten)."""

    PLATFORM_OPENAI = "openai"
    PLATFORM_GEMINI = "gemini"
    PLATFORM_CHOICES = [
        (PLATFORM_OPENAI, "OpenAI (Web Search)"),
        (PLATFORM_GEMINI, "Gemini (Google Search Grounding)"),
    ]

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_SUCCESS = "success"
    STATUS_FAILED = "failed"
    STATUS_RATE_LIMITED = "rate_limited"
    STATUS_TIMEOUT = "timeout"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_SUCCESS, "Success"),
        (STATUS_FAILED, "Failed"),
        (STATUS_RATE_LIMITED, "Rate Limited"),
        (STATUS_TIMEOUT, "Timeout"),
    ]
    CREDIT_NONE = "none"
    CREDIT_RESERVED = "reserved"
    CREDIT_CONSUMED = "consumed"
    CREDIT_RELEASED = "released"
    CREDIT_STATUS_CHOICES = [
        (CREDIT_NONE, "None"),
        (CREDIT_RESERVED, "Reserved"),
        (CREDIT_CONSUMED, "Consumed"),
        (CREDIT_RELEASED, "Released"),
    ]

    monitoring_run = models.ForeignKey(MonitoringRun, on_delete=models.CASCADE, related_name="executions")
    prompt = models.ForeignKey(GeoPrompt, null=True, blank=True, on_delete=models.SET_NULL, related_name="executions")
    prompt_text_snapshot = models.TextField()
    prompt_category_snapshot = models.CharField(max_length=32, default="service")
    platform = models.CharField(max_length=32, choices=PLATFORM_CHOICES, db_index=True)
    model_identifier = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    locked_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Timestamp when a worker claimed this execution to prevent duplicate concurrent processing.",
    )
    lock_token = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Unique fencing token assigned when a worker claims this execution; prevents stale workers from writing results after reclaim.",
    )
    search_executed = models.BooleanField(default=False)
    latency_ms = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True)
    executed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Per-execution frozen credit rate & reservation/settlement state
    credit_rate = models.ForeignKey(
        "subscriptions.ProviderCreditRate",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="provider_executions",
    )
    credit_rate_snapshot = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    credits_reserved = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    credits_consumed = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    credits_released = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    credit_status = models.CharField(
        max_length=16,
        choices=CREDIT_STATUS_CHOICES,
        default=CREDIT_NONE,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        db_table = "monitoring_provider_execution"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["monitoring_run", "prompt", "platform"],
                condition=Q(prompt__isnull=False),
                name="uniq_run_prompt_platform_exec",
            ),
        ]
        indexes = [
            models.Index(fields=["monitoring_run", "platform", "status"], name="monitoring__exec_pl_st_idx"),
            models.Index(fields=["status", "updated_at"], name="monitoring__status_upd_idx"),
        ]

    def save(self, *args, **kwargs) -> None:
        self.updated_at = timezone.now()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "updated_at" not in update_fields:
            kwargs["update_fields"] = list(update_fields) + ["updated_at"]
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"Exec #{self.id} [{self.platform}] ({self.status})"


class AIResponse(models.Model):
    """Complete stored AI response, search metadata, and raw JSONB provider payload."""

    execution = models.OneToOneField(ProviderExecution, on_delete=models.CASCADE, related_name="ai_response")
    answer_text = models.TextField()
    search_metadata = models.JSONField(default=dict, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    is_mock = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "monitoring_ai_response"

    def __str__(self) -> str:
        return f"AIResponse for Exec #{self.execution_id}"


class Citation(models.Model):
    """Official provider citation extracted from API metadata."""

    CLASS_CUSTOMER = "customer"
    CLASS_COMPETITOR = "competitor"
    CLASS_EXTERNAL = "external"
    CLASSIFICATION_CHOICES = [
        (CLASS_CUSTOMER, "Customer Website"),
        (CLASS_COMPETITOR, "Competitor Website"),
        (CLASS_EXTERNAL, "External Website"),
    ]

    ai_response = models.ForeignKey(AIResponse, on_delete=models.CASCADE, related_name="citations")
    monitoring_run = models.ForeignKey(MonitoringRun, on_delete=models.CASCADE, related_name="citations")
    prompt = models.ForeignKey(GeoPrompt, null=True, blank=True, on_delete=models.SET_NULL, related_name="citations")
    platform = models.CharField(max_length=32, db_index=True)
    original_url = models.URLField(max_length=1000)
    normalized_url = models.CharField(max_length=1000, db_index=True)
    normalized_domain = models.CharField(max_length=255, db_index=True)
    page_title = models.CharField(max_length=500, blank=True)
    classification = models.CharField(max_length=24, choices=CLASSIFICATION_CHOICES, db_index=True)
    competitor = models.ForeignKey(Competitor, null=True, blank=True, on_delete=models.SET_NULL, related_name="citations")
    source_type = models.CharField(max_length=40, default="url_citation")
    is_explicit_citation = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        db_index=True,
        help_text=(
            "True for verified explicit answer citations (OpenAI url_citation or Gemini supported grounding chunk); "
            "False for retrieved-only search sources; None for legacy records where citation status is unknown."
        ),
    )
    has_supporting_segment = models.BooleanField(
        default=False,
        help_text="True when provider metadata links this source to a specific supporting answer segment.",
    )
    chunk_index = models.PositiveSmallIntegerField(null=True, blank=True)
    snippet = models.TextField(blank=True)
    is_duplicate_in_response = models.BooleanField(default=False)
    cited_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "monitoring_citation"
        ordering = ["-cited_at", "id"]
        indexes = [
            models.Index(fields=["monitoring_run", "classification"], name="monitoring__cit_run_cl_idx"),
            models.Index(fields=["monitoring_run", "platform", "classification"], name="monitoring__cit_pl_cl_idx"),
            models.Index(fields=["monitoring_run", "is_explicit_citation"], name="monitoring__cit_run_exp_idx"),
            models.Index(fields=["normalized_domain", "platform"], name="monitoring__cit_dom_pl_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.classification}] {self.normalized_domain} ({self.platform})"


class BrandMention(models.Model):
    """Evidence-backed detection of customer business or competitor in an AI response."""

    ENTITY_BUSINESS = "business"
    ENTITY_COMPETITOR = "competitor"
    ENTITY_CHOICES = [
        (ENTITY_BUSINESS, "Customer Business"),
        (ENTITY_COMPETITOR, "Competitor"),
    ]

    SENTIMENT_RECOMMENDED = "recommended"
    SENTIMENT_NEUTRAL = "neutral"
    SENTIMENT_NEGATIVE = "negative"
    SENTIMENT_CHOICES = [
        (SENTIMENT_RECOMMENDED, "Positively Recommended"),
        (SENTIMENT_NEUTRAL, "Neutrally Mentioned"),
        (SENTIMENT_NEGATIVE, "Negatively Mentioned"),
    ]

    POSITION_TYPE_EXPLICIT_RANK = "explicit_rank"
    POSITION_TYPE_BULLET_ORDER = "bullet_order"
    POSITION_TYPE_APPEARANCE_ORDER = "appearance_order"
    POSITION_TYPE_NONE = "none"
    POSITION_TYPE_CHOICES = [
        (POSITION_TYPE_EXPLICIT_RANK, "Explicit Numbered Rank"),
        (POSITION_TYPE_BULLET_ORDER, "Bullet List Order"),
        (POSITION_TYPE_APPEARANCE_ORDER, "Prose Appearance Order"),
        (POSITION_TYPE_NONE, "None"),
    ]

    ai_response = models.ForeignKey(AIResponse, on_delete=models.CASCADE, related_name="brand_mentions")
    monitoring_run = models.ForeignKey(MonitoringRun, on_delete=models.CASCADE, related_name="brand_mentions")
    prompt = models.ForeignKey(GeoPrompt, null=True, blank=True, on_delete=models.SET_NULL, related_name="brand_mentions")
    platform = models.CharField(max_length=32, db_index=True)
    entity_type = models.CharField(max_length=20, choices=ENTITY_CHOICES, db_index=True)
    business = models.ForeignKey(Business, null=True, blank=True, on_delete=models.SET_NULL, related_name="brand_mentions")
    competitor = models.ForeignKey(Competitor, null=True, blank=True, on_delete=models.SET_NULL, related_name="brand_mentions")
    brand_name = models.CharField(max_length=255)
    matched_alias = models.CharField(max_length=255, blank=True)
    sentiment = models.CharField(max_length=20, choices=SENTIMENT_CHOICES, default=SENTIMENT_NEUTRAL, db_index=True)
    is_recommended = models.BooleanField(default=False, db_index=True)
    position = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Explicit numbered AI ranking only (e.g. 1, 2, 3 in a numbered list). Never populated from prose appearance order.",
    )
    appearance_order = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="1-based order in which this brand first appeared in the answer text.",
    )
    position_type = models.CharField(
        max_length=24,
        choices=POSITION_TYPE_CHOICES,
        default=POSITION_TYPE_NONE,
    )
    evidence_text = models.TextField()
    match_count = models.PositiveSmallIntegerField(default=1)
    confidence = models.FloatField(default=0.7)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "monitoring_brand_mention"
        ordering = ["position", "id"]
        indexes = [
            models.Index(fields=["monitoring_run", "entity_type", "platform"], name="monitoring__bm_run_et_idx"),
            models.Index(fields=["monitoring_run", "is_recommended"], name="monitoring__bm_run_rec_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.brand_name} ({self.sentiment}) [{self.platform}]"


class WeeklyMetric(models.Model):
    """Persisted historical visibility snapshot with explicit numerators, denominators, and methodology version."""

    PLATFORM_OVERALL = "overall"
    PLATFORM_OPENAI = "openai"
    PLATFORM_GEMINI = "gemini"
    PLATFORM_CHOICES = [
        (PLATFORM_OVERALL, "Overall"),
        (PLATFORM_OPENAI, "OpenAI"),
        (PLATFORM_GEMINI, "Gemini"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="weekly_metrics")
    monitoring_run = models.ForeignKey(
        MonitoringRun,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="weekly_metrics",
    )
    week_start = models.DateField(db_index=True)
    week_end = models.DateField()
    platform = models.CharField(max_length=24, choices=PLATFORM_CHOICES, db_index=True)
    methodology_version = models.CharField(max_length=32, default="1.0.0")

    total_planned = models.PositiveIntegerField(default=0)
    valid_responses = models.PositiveIntegerField(default=0)
    failed_executions = models.PositiveIntegerField(default=0)
    valid_searchable_responses = models.PositiveIntegerField(default=0)
    execution_success_rate = models.FloatField(null=True, blank=True)

    brand_mention_rate = models.FloatField(null=True, blank=True)
    brand_mention_num = models.PositiveIntegerField(default=0)
    brand_mention_den = models.PositiveIntegerField(default=0)

    website_citation_rate = models.FloatField(null=True, blank=True)
    website_citation_num = models.PositiveIntegerField(default=0)
    website_citation_den = models.PositiveIntegerField(default=0)

    recommendation_rate = models.FloatField(null=True, blank=True)
    recommendation_num = models.PositiveIntegerField(default=0)
    recommendation_den = models.PositiveIntegerField(default=0)

    share_of_voice_rate = models.FloatField(null=True, blank=True)
    share_of_voice_num = models.PositiveIntegerField(default=0)
    share_of_voice_den = models.PositiveIntegerField(default=0)

    competitor_breakdown = models.JSONField(default=dict, blank=True)
    calculated_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "monitoring_weekly_metric"
        ordering = ["-week_start", "-calculated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "monitoring_run", "platform"],
                condition=Q(monitoring_run__isnull=False),
                name="uniq_weekly_metric_run_platform",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "platform", "-week_start"], name="monitoring__wm_biz_pl_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.business.name} [{self.platform}] {self.week_start}"


class ProviderPricing(models.Model):
    """Versioned, Admin-configurable AI provider pricing rates (USD accounting currency)."""

    PROVIDER_OPENAI = "openai"
    PROVIDER_GEMINI = "gemini"
    PROVIDER_CHOICES = [
        (PROVIDER_OPENAI, "OpenAI"),
        (PROVIDER_GEMINI, "Gemini"),
    ]

    provider = models.CharField(max_length=32, choices=PROVIDER_CHOICES, db_index=True)
    model = models.CharField(max_length=120, db_index=True)
    version_label = models.CharField(max_length=40, help_text="Unique version identifier (e.g. v1-2026-12).")
    input_price_per_million = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("0.000000"),
        help_text="Price per 1,000,000 standard (non-cached) input tokens.",
    )
    output_price_per_million = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("0.000000"),
        help_text="Price per 1,000,000 output tokens.",
    )
    cached_input_price_per_million = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("0.000000"),
        help_text="Price per 1,000,000 cached input tokens (0 if not separately priced).",
    )
    reasoning_price_per_million = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("0.000000"),
        help_text="Optional separate price per 1,000,000 reasoning/thinking tokens (0 if billed inside output).",
    )
    search_price_per_unit = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("0.000000"),
        help_text="Price per billable web search call (OpenAI) or grounding query (Gemini).",
    )
    currency = models.CharField(max_length=8, default="USD")
    effective_from = models.DateField(default=timezone.localdate, db_index=True)
    effective_to = models.DateField(null=True, blank=True, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_placeholder = models.BooleanField(
        default=False,
        help_text="True for unconfigured seeded rates that Admin still needs to verify/update.",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_pricing_rules",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitoring_provider_pricing"
        ordering = ["provider", "model", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "model", "version_label"],
                name="uniq_provider_model_pricing_version",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}/{self.model} ({self.version_label}) {self.currency}"


class PlatformBudgetConfig(models.Model):
    """Singleton global platform AI spending controls and emergency provider disable switches."""

    monthly_openai_budget_usd = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Monthly OpenAI estimated spend cap in USD (blank = no platform cap).",
    )
    monthly_gemini_budget_usd = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Monthly Gemini estimated spend cap in USD (blank = no platform cap).",
    )
    monthly_combined_budget_usd = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Combined monthly OpenAI + Gemini estimated spend cap in USD (blank = no cap).",
    )
    daily_spending_threshold_usd = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Optional daily combined spending alert threshold in USD.",
    )
    warning_threshold_pct = models.PositiveSmallIntegerField(default=70)
    critical_threshold_pct = models.PositiveSmallIntegerField(default=90)
    hard_limit_enabled = models.BooleanField(
        default=True,
        help_text="When enabled, blocks new billable requests once a configured budget reaches 100%.",
    )
    openai_emergency_disabled = models.BooleanField(
        default=False,
        help_text="Emergency switch: immediately blocks new OpenAI requests without affecting completed runs.",
    )
    gemini_emergency_disabled = models.BooleanField(
        default=False,
        help_text="Emergency switch: immediately blocks new Gemini requests without affecting completed runs.",
    )
    usd_to_inr_rate = models.DecimalField(
        max_digits=10, decimal_places=4, default=Decimal("84.0000"),
        help_text="Display conversion rate only (original accounting amounts remain in USD).",
    )
    billing_timezone = models.CharField(
        max_length=64, default="Asia/Kolkata",
        help_text="Timezone defining monthly billing period boundaries.",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="budget_config_updates",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitoring_platform_budget_config"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return "Platform AI Budget Configuration"


class AIProviderSetting(models.Model):
    """Database-backed platform-level Admin availability toggle for each AI provider.

    API credentials are NEVER stored here; they stay strictly in server-side environment
    variables (`GEMINI_API_KEY`, `OPENAI_API_KEY`).
    """

    provider = models.CharField(
        max_length=32,
        unique=True,
        choices=ProviderExecution.PLATFORM_CHOICES,
        db_index=True,
    )
    is_enabled = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Admin-controlled platform activation switch. Takes effect immediately.",
    )
    notes = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_provider_setting_updates",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitoring_ai_provider_setting"
        ordering = ["provider"]

    def __str__(self) -> str:
        return f"{self.get_provider_display()} ({'Enabled' if self.is_enabled else 'Disabled'})"


class CostAlert(models.Model):
    """Deduplicated in-app Admin alert for customer limits, platform budgets, failures, and retry spikes."""

    SEV_INFO = "info"
    SEV_WARNING = "warning"
    SEV_CRITICAL = "critical"
    SEVERITY_CHOICES = [
        (SEV_INFO, "Info"),
        (SEV_WARNING, "Warning"),
        (SEV_CRITICAL, "Critical"),
    ]

    alert_type = models.CharField(max_length=64, db_index=True)
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default=SEV_WARNING, db_index=True)
    dedup_key = models.CharField(max_length=180, unique=True)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_alerts",
    )
    business = models.ForeignKey(
        Business,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cost_alerts",
    )
    provider = models.CharField(max_length=32, blank=True, db_index=True)
    period_key = models.CharField(max_length=20, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    message = models.TextField()
    current_value = models.CharField(max_length=80, blank=True)
    limit_value = models.CharField(max_length=80, blank=True)
    is_acknowledged = models.BooleanField(default=False, db_index=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="acknowledged_cost_alerts",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "monitoring_cost_alert"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["is_acknowledged", "-created_at"], name="cost_alert_ack_dt_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.severity}] {self.title}"


class APIUsageLog(models.Model):
    """Unified immutable-style ledger of every external AI API request, token usage, cost, and error (no secrets)."""

    COST_BASIS_ESTIMATED = "estimated"
    COST_BASIS_UNKNOWN = "unknown"
    COST_BASIS_NON_BILLABLE = "non_billable"
    COST_BASIS_ADJUSTED = "adjusted"
    COST_BASIS_CHOICES = [
        (COST_BASIS_ESTIMATED, "Estimated Cost"),
        (COST_BASIS_UNKNOWN, "Usage or Pricing Unavailable"),
        (COST_BASIS_NON_BILLABLE, "No Billable Usage"),
        (COST_BASIS_ADJUSTED, "Admin Adjusted"),
    ]

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ai_usage_logs",
        db_index=True,
    )
    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="api_usage_logs")
    monitoring_run = models.ForeignKey(
        MonitoringRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="api_usage_logs"
    )
    execution = models.ForeignKey(
        ProviderExecution, null=True, blank=True, on_delete=models.SET_NULL, related_name="api_usage_logs"
    )
    attempt_number = models.PositiveSmallIntegerField(
        default=1,
        help_text="Execution attempt number for exact-once usage accounting per attempt.",
    )
    platform = models.CharField(max_length=32, db_index=True)
    model_identifier = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=24, db_index=True)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    error_category = models.CharField(max_length=40, blank=True)
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    cached_input_tokens = models.PositiveIntegerField(null=True, blank=True)
    reasoning_tokens = models.PositiveIntegerField(null=True, blank=True)
    total_tokens = models.PositiveIntegerField(null=True, blank=True)
    search_calls = models.PositiveIntegerField(default=0)
    search_queries_count = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Actual search/grounding queries exposed by the provider; NULL when unavailable.",
    )
    billable_search_actions = models.PositiveIntegerField(null=True, blank=True)
    latency_ms = models.PositiveIntegerField(default=0)
    is_mock = models.BooleanField(default=False)
    pricing_rule = models.ForeignKey(
        ProviderPricing,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="usage_logs",
    )
    pricing_version = models.CharField(max_length=40, blank=True)
    token_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, null=True, blank=True)
    search_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, null=True, blank=True)
    other_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, default=Decimal("0.00000000"))
    total_cost_usd = models.DecimalField(max_digits=14, decimal_places=8, null=True, blank=True)
    currency = models.CharField(max_length=8, default="USD")
    cost_basis = models.CharField(
        max_length=24,
        choices=COST_BASIS_CHOICES,
        default=COST_BASIS_UNKNOWN,
        db_index=True,
    )
    inr_conversion_rate_snapshot = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)
    is_finalized = models.BooleanField(default=True)
    adjustment_notes = models.TextField(blank=True)
    raw_usage_metadata = models.JSONField(default=dict, blank=True)
    error_summary = models.CharField(max_length=500, blank=True)
    logged_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "monitoring_api_usage_log"
        ordering = ["-logged_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["execution", "attempt_number"],
                condition=Q(execution__isnull=False),
                name="uniq_usage_log_exec_attempt",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "platform", "-logged_at"], name="monitoring__api_biz_pl_idx"),
            models.Index(fields=["customer", "platform", "-logged_at"], name="monitoring__api_cust_pl_idx"),
            models.Index(fields=["platform", "model_identifier", "-logged_at"], name="monitoring__api_pl_mod_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.platform} ({self.status}) tokens={self.total_tokens} cost={self.total_cost_usd}"
