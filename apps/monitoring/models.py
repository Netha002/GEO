"""Historical AI visibility monitoring models, responses, citations, mentions, weekly metrics, and API logs."""
from __future__ import annotations

import uuid
from datetime import timedelta, timezone as dt_timezone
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

    business = models.OneToOneField(Business, on_delete=models.CASCADE, related_name="monitoring_schedule")
    is_enabled = models.BooleanField(default=True)
    frequency_days = models.PositiveIntegerField(default=7)
    preferred_weekday = models.PositiveSmallIntegerField(choices=WEEKDAY_CHOICES, default=0)
    run_hour_utc = models.PositiveSmallIntegerField(default=3)
    enabled_platforms = models.JSONField(default=list)
    next_run_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "monitoring_schedule"

    def save(self, *args, **kwargs) -> None:
        if not self.enabled_platforms:
            self.enabled_platforms = ["openai", "gemini"]
        if self.is_enabled and not self.next_run_at:
            self.next_run_at = self.compute_next_run()
        super().save(*args, **kwargs)

    def compute_next_run(self, from_dt=None):
        """Compute the next scheduled execution timestamp consistently in UTC.

        - Weekly schedules (`frequency_days == 7`) align to `preferred_weekday` and `run_hour_utc`.
        - Daily (`1`), Every 3 Days (`3`), and custom intervals advance in `frequency_days` steps
          anchored to `run_hour_utc` UTC without jumping to `preferred_weekday`.
        """
        base = (from_dt or timezone.now()).astimezone(dt_timezone.utc)
        freq = max(1, int(self.frequency_days or 7))

        if freq == 7:
            days_ahead = (self.preferred_weekday - base.weekday()) % 7
            candidate = (base + timedelta(days=days_ahead)).replace(
                hour=self.run_hour_utc, minute=0, second=0, microsecond=0
            )
            while candidate <= base:
                candidate += timedelta(days=7)
            return candidate

        candidate = base.replace(hour=self.run_hour_utc, minute=0, second=0, microsecond=0)
        while candidate <= base:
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


class APIUsageLog(models.Model):
    """Audit trail of every external AI API request, token usage, latency, and error (no secrets stored)."""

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
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    total_tokens = models.PositiveIntegerField(null=True, blank=True)
    search_calls = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(default=0)
    is_mock = models.BooleanField(default=False)
    error_summary = models.CharField(max_length=500, blank=True)
    logged_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "monitoring_api_usage_log"
        ordering = ["-logged_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["execution", "attempt_number"],
                condition=Q(execution__isnull=False),
                name="uniq_usage_log_exec_attempt",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "platform", "-logged_at"], name="monitoring__api_biz_pl_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.platform} ({self.status}) tokens={self.total_tokens}"
