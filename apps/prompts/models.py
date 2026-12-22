"""GEO benchmark prompts and versioned benchmark sets for longitudinal comparability."""
from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.businesses.models import Business


class GeoPrompt(models.Model):
    """Individual benchmark question tracked across AI platforms."""

    CAT_LOCATION = "location"
    CAT_SERVICE = "service"
    CAT_COMMERCIAL = "commercial"
    CAT_INFORMATIONAL = "informational"
    CAT_CUSTOM = "custom"
    CATEGORY_CHOICES = [
        (CAT_LOCATION, "Location-Based"),
        (CAT_SERVICE, "Service-Based"),
        (CAT_COMMERCIAL, "Commercial Intent"),
        (CAT_INFORMATIONAL, "Informational"),
        (CAT_CUSTOM, "Custom"),
    ]

    SRC_TEMPLATE = "template"
    SRC_AI = "ai_assisted"
    SRC_MANUAL = "manual"
    SOURCE_CHOICES = [
        (SRC_TEMPLATE, "Template Generated"),
        (SRC_AI, "AI Assisted"),
        (SRC_MANUAL, "Manual Custom"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="geo_prompts")
    question_text = models.TextField()
    category = models.CharField(max_length=32, choices=CATEGORY_CHOICES, default=CAT_SERVICE)
    source = models.CharField(max_length=32, choices=SOURCE_CHOICES, default=SRC_TEMPLATE)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "prompts_geo_prompt"
        ordering = ["display_order", "id"]
        indexes = [
            models.Index(fields=["business", "is_active"], name="prompts_geo_busines_12a4f1_idx"),
            models.Index(fields=["business", "category"], name="prompts_geo_busines_99c3b8_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.category}] {self.question_text[:80]}"


class PromptSetVersion(models.Model):
    """Immutable approved snapshot of active benchmark questions so historical runs stay comparable."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="prompt_set_versions")
    version_number = models.PositiveIntegerField()
    label = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    is_approved = models.BooleanField(default=False)
    is_current = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_prompt_sets",
    )
    prompts_snapshot = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "prompts_set_version"
        ordering = ["-version_number"]
        constraints = [
            models.UniqueConstraint(fields=["business", "version_number"], name="uniq_business_prompt_version"),
        ]
        indexes = [
            models.Index(fields=["business", "is_current"], name="prompts_set_busines_41d2e5_idx"),
        ]

    @property
    def question_count(self) -> int:
        return len(self.prompts_snapshot or [])

    @classmethod
    def create_approved_snapshot(cls, business: Business, user, label: str = "", notes: str = "") -> "PromptSetVersion":
        active_prompts = list(business.geo_prompts.filter(is_active=True).order_by("display_order", "id"))
        if not active_prompts:
            raise ValueError("Cannot approve a benchmark set with zero active questions.")
        last = cls.objects.filter(business=business).order_by("-version_number").first()
        next_ver = (last.version_number + 1) if last else 1
        cls.objects.filter(business=business, is_current=True).update(is_current=False)
        snapshot = [
            {
                "prompt_id": p.id,
                "question_text": p.question_text,
                "category": p.category,
                "source": p.source,
            }
            for p in active_prompts
        ]
        return cls.objects.create(
            business=business,
            version_number=next_ver,
            label=label or f"v{next_ver} Approved Benchmark",
            notes=notes,
            is_approved=True,
            is_current=True,
            approved_at=timezone.now(),
            approved_by=user,
            prompts_snapshot=snapshot,
        )

    def __str__(self) -> str:
        return f"{self.business.name} - v{self.version_number}"
