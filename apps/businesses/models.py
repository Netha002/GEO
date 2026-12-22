"""Business, BusinessService, BrandAlias, and Competitor models with strict tenant isolation."""
from __future__ import annotations

from django.conf import settings
from django.db import models

from apps.businesses.validators import validate_public_http_url
from apps.monitoring.services.citation_analyzer import normalize_domain


class Business(models.Model):
    """Customer-owned business tracked across AI search platforms."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="businesses",
    )
    name = models.CharField(max_length=255)
    website_url = models.URLField(max_length=500, validators=[validate_public_http_url])
    normalized_domain = models.CharField(max_length=255, editable=False, db_index=True)
    category = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    country = models.CharField(max_length=100, default="India")
    state = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=100)
    contact_email = models.EmailField()
    is_active = models.BooleanField(default=True)
    is_demo_data = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "businesses_business"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "name"], name="uniq_business_owner_name"),
        ]
        indexes = [
            models.Index(fields=["owner", "is_active"], name="businesses__owner_i_06e2e4_idx"),
            models.Index(fields=["normalized_domain"], name="businesses__normali_1e4a8c_idx"),
        ]

    def save(self, *args, **kwargs) -> None:
        self.normalized_domain = normalize_domain(self.website_url)
        super().save(*args, **kwargs)

    def location_label(self) -> str:
        parts = [p for p in [self.city, self.state, self.country] if p]
        return ", ".join(parts)

    def __str__(self) -> str:
        return f"{self.name} ({self.city})"


class BusinessService(models.Model):
    """Individual service or speciality offered by a Business."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="services")
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=400, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "businesses_service"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "name"], name="uniq_business_service_name"),
        ]

    def __str__(self) -> str:
        return f"{self.business.name} - {self.name}"


class BrandAlias(models.Model):
    """Alternative brand names, abbreviations, or trading names used for deterministic matching."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="aliases")
    alias_name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "businesses_brand_alias"
        ordering = ["alias_name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "alias_name"], name="uniq_business_alias"),
        ]

    def __str__(self) -> str:
        return f"{self.alias_name} ({self.business.name})"


class Competitor(models.Model):
    """Customer-configured competitor tracked in AI responses and citations."""

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="competitors")
    name = models.CharField(max_length=255)
    website_url = models.URLField(max_length=500, blank=True, validators=[validate_public_http_url])
    normalized_domain = models.CharField(max_length=255, blank=True, editable=False, db_index=True)
    category = models.CharField(max_length=150, blank=True)
    location = models.CharField(max_length=200, blank=True)
    alternative_names = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "businesses_competitor"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["business", "name"], name="uniq_business_competitor_name"),
        ]
        indexes = [
            models.Index(fields=["business", "is_active"], name="businesses__busines_a91b22_idx"),
        ]

    def save(self, *args, **kwargs) -> None:
        self.normalized_domain = normalize_domain(self.website_url) if self.website_url else ""
        if not isinstance(self.alternative_names, list):
            self.alternative_names = []
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.name} (competitor of {self.business.name})"
