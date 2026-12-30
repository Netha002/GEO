"""Models for GEO Growth Center: AI Growth Assistant, Targets, Roadmaps, Tasks & Content Drafts."""
from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models

from apps.businesses.models import Business


DATA_SOURCE_GEMINI = "gemini_geo"
DATA_SOURCE_GSC_ORGANIC = "search_console_organic"
DATA_SOURCE_GSC_GENAI = "search_console_genai"
DATA_SOURCE_GBP = "google_business_profile"
DATA_SOURCE_CHOICES = [
    (DATA_SOURCE_GEMINI, "Gemini AI Monitoring"),
    (DATA_SOURCE_GSC_ORGANIC, "Google Search Console (Organic)"),
    (DATA_SOURCE_GSC_GENAI, "Google Search Console (AI Overviews & AI Mode)"),
    (DATA_SOURCE_GBP, "Google Business Profile"),
]

PRIORITY_HIGH = "high"
PRIORITY_MEDIUM = "medium"
PRIORITY_LOW = "low"
PRIORITY_CHOICES = [
    (PRIORITY_HIGH, "High"),
    (PRIORITY_MEDIUM, "Medium"),
    (PRIORITY_LOW, "Low"),
]


class GrowthAssistantThread(models.Model):
    """Per-business conversational thread for the AI GEO Growth Assistant."""

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="growth_threads",
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="growth_threads",
    )
    title = models.CharField(max_length=200, default="GEO Growth Conversation")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "growth_assistant_thread"
        ordering = ["-updated_at", "-id"]

    def __str__(self) -> str:
        return f"Thread #{self.id} — {self.business.name}"


class GrowthAssistantMessage(models.Model):
    """Single message within an AI Growth Assistant thread with explicit source attribution."""

    ROLE_USER = "user"
    ROLE_ASSISTANT = "assistant"
    ROLE_CHOICES = [
        (ROLE_USER, "Customer"),
        (ROLE_ASSISTANT, "AI Growth Assistant"),
    ]

    PROVIDER_GEMINI = "gemini"
    PROVIDER_LOCAL = "evidence_local"
    PROVIDER_CHOICES = [
        (PROVIDER_GEMINI, "Google Gemini"),
        (PROVIDER_LOCAL, "Stored Data Evidence Engine"),
    ]

    thread = models.ForeignKey(
        GrowthAssistantThread,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES)
    content = models.TextField()
    context_sources_used = models.JSONField(default=list, blank=True)
    ai_provider = models.CharField(
        max_length=24,
        choices=PROVIDER_CHOICES,
        default=PROVIDER_LOCAL,
    )
    used_external_ai = models.BooleanField(default=False)
    credits_charged = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "growth_assistant_message"
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"[{self.role}] Thread #{self.thread_id}"


class GrowthTarget(models.Model):
    """Data-driven business visibility target clearly separating measured baseline from proposed goal."""

    STATUS_SUGGESTED = "suggested"
    STATUS_ACCEPTED = "accepted"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_ACHIEVED = "achieved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_SUGGESTED, "Suggested"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_IN_PROGRESS, "In Progress"),
        (STATUS_ACHIEVED, "Achieved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="growth_targets",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_growth_targets",
    )
    title = models.CharField(max_length=240)
    data_source = models.CharField(max_length=32, choices=DATA_SOURCE_CHOICES, db_index=True)
    metric_key = models.CharField(max_length=80)
    baseline_value = models.FloatField(null=True, blank=True)
    baseline_label = models.CharField(max_length=120, blank=True)
    target_value = models.FloatField(null=True, blank=True)
    target_label = models.CharField(max_length=120, blank=True)
    measurement_period_days = models.PositiveSmallIntegerField(default=30)
    explanation = models.TextField(blank=True)
    supporting_evidence = models.JSONField(default=dict, blank=True)
    priority = models.CharField(max_length=16, choices=PRIORITY_CHOICES, default=PRIORITY_MEDIUM)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_SUGGESTED,
        db_index=True,
    )
    is_ai_proposed = models.BooleanField(default=True)
    disclaimer = models.CharField(
        max_length=300,
        default="AI-proposed goal based on measured baseline data. Improvements are not guaranteed and search/AI results fluctuate naturally.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "growth_target"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.title} ({self.get_status_display()})"


class GrowthRoadmap(models.Model):
    """Personalised 30-day or 90-day evidence-backed improvement roadmap."""

    HORIZON_30 = 30
    HORIZON_90 = 90
    HORIZON_CHOICES = [
        (HORIZON_30, "30-Day Roadmap"),
        (HORIZON_90, "90-Day Roadmap"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="growth_roadmaps",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_growth_roadmaps",
    )
    horizon_days = models.PositiveSmallIntegerField(choices=HORIZON_CHOICES, default=30)
    title = models.CharField(max_length=240)
    summary = models.TextField(blank=True)
    sources_included = models.JSONField(default=list, blank=True)
    generated_via = models.CharField(max_length=32, default="evidence_local")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "growth_roadmap"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.title} ({self.horizon_days}d)"


class GrowthTask(models.Model):
    """Actionable improvement task with evidence, lifecycle status, and before/after baseline snapshot."""

    CAT_WEBSITE = "website"
    CAT_GSC = "google_search"
    CAT_GBP = "google_business_profile"
    CAT_GEMINI = "gemini_geo"
    CATEGORY_CHOICES = [
        (CAT_WEBSITE, "Website Improvements"),
        (CAT_GSC, "Google Search Opportunities"),
        (CAT_GBP, "Google Business Profile"),
        (CAT_GEMINI, "Gemini GEO Visibility"),
    ]

    PHASE_1 = "days_1_30"
    PHASE_2 = "days_31_60"
    PHASE_3 = "days_61_90"
    PHASE_CHOICES = [
        (PHASE_1, "Days 1–30"),
        (PHASE_2, "Days 31–60"),
        (PHASE_3, "Days 61–90"),
    ]

    STATUS_SUGGESTED = "suggested"
    STATUS_ACCEPTED = "accepted"
    STATUS_PLANNED = "planned"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_COMPLETED = "completed"
    STATUS_DISMISSED = "dismissed"
    STATUS_CHOICES = [
        (STATUS_SUGGESTED, "Suggested"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_PLANNED, "Planned"),
        (STATUS_IN_PROGRESS, "In Progress"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_DISMISSED, "Dismissed"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="growth_tasks",
    )
    roadmap = models.ForeignKey(
        GrowthRoadmap,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tasks",
    )
    target = models.ForeignKey(
        GrowthTarget,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tasks",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_growth_tasks",
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=32, choices=CATEGORY_CHOICES, default=CAT_WEBSITE, db_index=True)
    data_source = models.CharField(max_length=32, choices=DATA_SOURCE_CHOICES, default=DATA_SOURCE_GEMINI)
    supporting_evidence = models.JSONField(default=dict, blank=True)
    priority = models.CharField(max_length=16, choices=PRIORITY_CHOICES, default=PRIORITY_MEDIUM)
    horizon_phase = models.CharField(max_length=20, choices=PHASE_CHOICES, default=PHASE_1)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_SUGGESTED,
        db_index=True,
    )
    target_page_url = models.CharField(max_length=500, blank=True)
    linked_prompt_ids = models.JSONField(default=list, blank=True)
    change_summary = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    baseline_snapshot = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "growth_task"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["business", "status"], name="growth_task_biz_st_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.title} [{self.get_status_display()}]"


class TaskContentDraft(models.Model):
    """Editable AI-assisted draft linked to a GrowthTask (never auto-published externally)."""

    TYPE_SERVICE_PAGE = "service_page"
    TYPE_FAQ = "faq"
    TYPE_ARTICLE_OUTLINE = "article_outline"
    TYPE_META_TAGS = "meta_tags"
    TYPE_STRUCTURED_DATA = "structured_data"
    TYPE_GBP_CHECKLIST = "gbp_checklist"
    TYPE_CONSISTENCY_CHECK = "consistency_check"
    TYPE_PAGE_IMPROVEMENT = "page_improvement"
    TYPE_CHOICES = [
        (TYPE_SERVICE_PAGE, "Service Page Content Draft"),
        (TYPE_FAQ, "Customer FAQ Draft"),
        (TYPE_ARTICLE_OUTLINE, "Article / Guide Outline"),
        (TYPE_META_TAGS, "Meta Title & Description Draft"),
        (TYPE_STRUCTURED_DATA, "Structured Data (JSON-LD) Suggestion"),
        (TYPE_GBP_CHECKLIST, "Google Business Profile Checklist"),
        (TYPE_CONSISTENCY_CHECK, "Business Info Consistency Check"),
        (TYPE_PAGE_IMPROVEMENT, "Website Page Improvement Suggestions"),
    ]

    task = models.ForeignKey(
        GrowthTask,
        on_delete=models.CASCADE,
        related_name="content_drafts",
    )
    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="content_drafts",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_content_drafts",
    )
    draft_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    title = models.CharField(max_length=255)
    content = models.TextField()
    generated_via = models.CharField(max_length=32, default="evidence_local")
    is_approved_by_customer = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "growth_task_content_draft"
        ordering = ["-updated_at", "-id"]

    def __str__(self) -> str:
        return f"{self.get_draft_type_display()} — {self.title}"
