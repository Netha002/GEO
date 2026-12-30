"""Models for Google Search Console & Google Business Profile OAuth, mappings, metrics & audit logs.

Security & privacy rules:
- All OAuth access tokens, refresh tokens, and client secrets are encrypted at rest via Fernet.
- Tokens and secrets are never exposed to templates, JavaScript, or logs.
- `avg_position` is ALWAYS NULL for Search Console `scope="generativeAi"`.
- `BusinessProfileDailyMetric.value` distinguishes NULL (not returned by API) from 0 (zero activity).
- Search Console and Business Profile data synchronization NEVER consume AI Answer Credits.
"""
from __future__ import annotations

import os
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.businesses.models import Business
from apps.google_integrations.token_crypto import decrypt_secret, encrypt_secret, mask_secret


DEFAULT_ENABLED_GOOGLE_APIS = [
    "searchconsole.googleapis.com",
    "mybusinessaccountmanagement.googleapis.com",
    "mybusinessbusinessinformation.googleapis.com",
    "businessprofileperformance.googleapis.com",
]


class GoogleIntegrationConfig(models.Model):
    """Singleton platform-level Google OAuth & API readiness configuration (Admin-managed)."""

    APPROVAL_NOT_SUBMITTED = "not_submitted"
    APPROVAL_PENDING = "pending_review"
    APPROVAL_APPROVED = "approved"
    APPROVAL_REJECTED = "rejected"
    APPROVAL_STATUS_CHOICES = [
        (APPROVAL_NOT_SUBMITTED, "Not Submitted"),
        (APPROVAL_PENDING, "Pending Google Approval"),
        (APPROVAL_APPROVED, "Approved"),
        (APPROVAL_REJECTED, "Rejected / Action Needed"),
    ]

    gsc_enabled = models.BooleanField(
        default=True,
        help_text="Allow customers to connect Google Search Console (read-only).",
    )
    gbp_enabled = models.BooleanField(
        default=False,
        help_text="Allow customers to connect Google Business Profile (requires Google API approval).",
    )
    oauth_client_id = models.CharField(
        max_length=255,
        blank=True,
        help_text="Optional override for GOOGLE_OAUTH_CLIENT_ID environment variable.",
    )
    encrypted_oauth_client_secret = models.TextField(
        blank=True,
        help_text="Encrypted override for GOOGLE_OAUTH_CLIENT_SECRET (write-only; never displayed).",
    )
    gbp_cloud_project_id = models.CharField(max_length=128, blank=True)
    gbp_approval_status = models.CharField(
        max_length=32,
        choices=APPROVAL_STATUS_CHOICES,
        default=APPROVAL_NOT_SUBMITTED,
    )
    gbp_approval_notes = models.TextField(blank=True)
    gbp_prerequisite_verified_60d = models.BooleanField(
        default=False,
        help_text="Applicant manages a verified Business Profile active for at least 60 days.",
    )
    gbp_prerequisite_website_listed = models.BooleanField(
        default=False,
        help_text="Verified Business Profile lists an appropriate business website.",
    )
    gbp_enabled_apis = models.JSONField(default=list, blank=True)
    gsc_default_lookback_days = models.PositiveSmallIntegerField(default=28)
    gbp_default_lookback_days = models.PositiveSmallIntegerField(default=28)
    sync_cooldown_minutes = models.PositiveSmallIntegerField(default=30)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="google_config_updates",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "google_integration_config"
        verbose_name = "Google Integration Configuration"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def get_effective_client_id(self) -> str:
        return (
            (self.oauth_client_id or "").strip()
            or os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
            or str(getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "") or "").strip()
        )

    def get_effective_client_secret(self) -> str:
        if self.encrypted_oauth_client_secret:
            try:
                decrypted = decrypt_secret(self.encrypted_oauth_client_secret)
                if decrypted:
                    return decrypted.strip()
            except ValueError:
                pass
        return (
            os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
            or str(getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "") or "").strip()
        )

    def set_client_secret(self, raw_secret: str) -> None:
        cleaned = (raw_secret or "").strip()
        if cleaned:
            self.encrypted_oauth_client_secret = encrypt_secret(cleaned)

    def clear_client_secret(self) -> None:
        self.encrypted_oauth_client_secret = ""

    def has_oauth_credentials(self) -> bool:
        return bool(self.get_effective_client_id() and self.get_effective_client_secret())

    def masked_client_secret_hint(self) -> str:
        secret = self.get_effective_client_secret()
        return mask_secret(secret) if secret else ""

    def is_gsc_ready(self) -> bool:
        return bool(self.gsc_enabled and self.has_oauth_credentials())

    def is_gbp_ready(self) -> bool:
        return bool(
            self.gbp_enabled
            and self.has_oauth_credentials()
            and self.gbp_approval_status == self.APPROVAL_APPROVED
        )

    def gsc_readiness_issues(self) -> list[str]:
        issues: list[str] = []
        if not self.gsc_enabled:
            issues.append("Google Search Console integration is globally disabled by Admin.")
        if not self.get_effective_client_id():
            issues.append("Google OAuth Client ID is not configured.")
        if not self.get_effective_client_secret():
            issues.append("Google OAuth Client Secret is not configured.")
        return issues

    def gbp_readiness_issues(self) -> list[str]:
        issues: list[str] = []
        if not self.gbp_enabled:
            issues.append("Google Business Profile integration is globally disabled by Admin.")
        if self.gbp_approval_status != self.APPROVAL_APPROVED:
            issues.append(
                f"Google Business Profile API access is not approved yet (current status: {self.get_gbp_approval_status_display()})."
            )
        if not self.get_effective_client_id():
            issues.append("Google OAuth Client ID is not configured.")
        if not self.get_effective_client_secret():
            issues.append("Google OAuth Client Secret is not configured.")
        return issues

    def __str__(self) -> str:
        return "Google Integration Configuration"


class GoogleOAuthConnection(models.Model):
    """Per-customer encrypted Google OAuth 2.0 connection (strictly never shared across customers)."""

    SERVICE_GSC = "gsc"
    SERVICE_GBP = "gbp"
    SERVICE_CHOICES = [
        (SERVICE_GSC, "Google Search Console"),
        (SERVICE_GBP, "Google Business Profile"),
    ]

    STATUS_CONNECTED = "connected"
    STATUS_EXPIRED = "token_expired"
    STATUS_REVOKED = "revoked"
    STATUS_ERROR = "error"
    STATUS_DISCONNECTED = "disconnected"
    STATUS_CHOICES = [
        (STATUS_CONNECTED, "Connected"),
        (STATUS_EXPIRED, "Token Expired"),
        (STATUS_REVOKED, "Access Revoked"),
        (STATUS_ERROR, "Connection Error"),
        (STATUS_DISCONNECTED, "Disconnected"),
    ]

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="google_connections",
    )
    service_type = models.CharField(max_length=16, choices=SERVICE_CHOICES, db_index=True)
    account_label = models.CharField(max_length=255, blank=True)
    granted_scopes = models.JSONField(default=list, blank=True)
    encrypted_access_token = models.TextField(blank=True)
    encrypted_refresh_token = models.TextField(blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_CONNECTED,
        db_index=True,
    )
    last_error = models.TextField(blank=True)
    connected_at = models.DateTimeField(default=timezone.now)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "google_oauth_connection"
        ordering = ["-connected_at", "-id"]
        indexes = [
            models.Index(fields=["customer", "service_type", "status"], name="gconn_cust_svc_st_idx"),
        ]

    def set_tokens(
        self,
        access_token: str,
        refresh_token: str | None = None,
        expires_in: int | None = None,
    ) -> None:
        if access_token:
            self.encrypted_access_token = encrypt_secret(access_token)
        if refresh_token:
            self.encrypted_refresh_token = encrypt_secret(refresh_token)
        if expires_in is not None:
            self.token_expires_at = timezone.now() + timedelta(seconds=max(0, int(expires_in)))

    def get_access_token(self) -> str:
        return decrypt_secret(self.encrypted_access_token) if self.encrypted_access_token else ""

    def get_refresh_token(self) -> str:
        return decrypt_secret(self.encrypted_refresh_token) if self.encrypted_refresh_token else ""

    def clear_tokens(self) -> None:
        self.encrypted_access_token = ""
        self.encrypted_refresh_token = ""
        self.token_expires_at = None

    def is_token_expired(self, buffer_seconds: int = 120) -> bool:
        if not self.token_expires_at:
            return not bool(self.encrypted_access_token)
        return timezone.now() >= (self.token_expires_at - timedelta(seconds=buffer_seconds))

    def __str__(self) -> str:
        label = self.account_label or f"Connection #{self.id}"
        return f"{self.get_service_type_display()} — {self.customer.username} ({label}, {self.status})"


class GoogleOAuthState(models.Model):
    """Single-use, expiring OAuth 2.0 CSRF state token bound to a specific customer & service."""

    state_token = models.CharField(max_length=128, unique=True, db_index=True)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="google_oauth_states",
    )
    business = models.ForeignKey(
        Business,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="google_oauth_states",
    )
    service_type = models.CharField(max_length=16, choices=GoogleOAuthConnection.SERVICE_CHOICES)
    redirect_after = models.CharField(max_length=500, blank=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "google_oauth_state"

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    def __str__(self) -> str:
        return f"OAuthState [{self.service_type}] customer={self.customer_id}"


class GoogleIntegrationAuditLog(models.Model):
    """Sanitized audit trail of connection, mapping, token refresh, revocation, and data-deletion events.

    Never stores tokens, secrets, or customer analytics content.
    """

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="google_audit_logs",
    )
    business = models.ForeignKey(
        Business,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="google_audit_logs",
    )
    service_type = models.CharField(max_length=16, db_index=True)
    event_type = models.CharField(max_length=48, db_index=True)
    status = models.CharField(max_length=24, default="ok")
    message = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "google_integration_audit_log"
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"[{self.service_type}:{self.event_type}] {self.status}"


class GoogleSyncLog(models.Model):
    """Operational log of each Google Search Console / Business Profile sync (no customer metrics inside)."""

    STATUS_SUCCESS = "success"
    STATUS_PARTIAL = "partial"
    STATUS_FAILED = "failed"
    STATUS_RATE_LIMITED = "rate_limited"
    STATUS_REVOKED = "revoked"
    STATUS_CHOICES = [
        (STATUS_SUCCESS, "Success"),
        (STATUS_PARTIAL, "Partial Sync"),
        (STATUS_FAILED, "Failed"),
        (STATUS_RATE_LIMITED, "Rate Limited"),
        (STATUS_REVOKED, "Access Revoked"),
    ]

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="google_sync_logs",
    )
    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="google_sync_logs",
    )
    service_type = models.CharField(max_length=16, choices=GoogleOAuthConnection.SERVICE_CHOICES, db_index=True)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, db_index=True)
    date_start = models.DateField(null=True, blank=True)
    date_end = models.DateField(null=True, blank=True)
    api_calls_count = models.PositiveIntegerField(default=0)
    rows_synced = models.PositiveIntegerField(default=0)
    warnings = models.JSONField(default=list, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "google_sync_log"
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"Sync [{self.service_type}] biz={self.business_id} ({self.status})"


class SearchConsolePropertyMapping(models.Model):
    """Explicit mapping from one GEO Business to one verified Google Search Console property."""

    MATCH_EXACT = "exact_match"
    MATCH_SUBDOMAIN = "subdomain_match"
    MATCH_OVERRIDE = "mismatch_override"
    MATCH_CHOICES = [
        (MATCH_EXACT, "Exact Domain Match"),
        (MATCH_SUBDOMAIN, "Subdomain Match"),
        (MATCH_OVERRIDE, "Different Domain (Confirmed)"),
    ]

    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="gsc_mapping",
    )
    connection = models.ForeignKey(
        GoogleOAuthConnection,
        on_delete=models.CASCADE,
        related_name="gsc_mappings",
    )
    site_url = models.CharField(max_length=500)
    permission_level = models.CharField(max_length=40, blank=True)
    domain_match_status = models.CharField(max_length=32, choices=MATCH_CHOICES, default=MATCH_EXACT)
    is_active = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_status = models.CharField(max_length=24, default="never")
    last_sync_error = models.TextField(blank=True)
    data_start_date = models.DateField(null=True, blank=True)
    data_end_date = models.DateField(null=True, blank=True)
    genai_available = models.BooleanField(default=False)
    genai_note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "google_gsc_property_mapping"

    def __str__(self) -> str:
        return f"GSC {self.business.name} -> {self.site_url}"


class SearchConsoleDailyMetric(models.Model):
    """Daily Search Console metrics kept strictly separated by scope (`overall` vs `generativeAi`)."""

    SCOPE_OVERALL = "overall"
    SCOPE_GENAI = "generativeAi"
    SCOPE_CHOICES = [
        (SCOPE_OVERALL, "Organic Search"),
        (SCOPE_GENAI, "Google AI Overviews & AI Mode"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="gsc_daily_metrics",
    )
    mapping = models.ForeignKey(
        SearchConsolePropertyMapping,
        on_delete=models.CASCADE,
        related_name="daily_metrics",
    )
    metric_date = models.DateField(db_index=True)
    scope = models.CharField(max_length=24, choices=SCOPE_CHOICES, default=SCOPE_OVERALL, db_index=True)
    search_type = models.CharField(max_length=24, default="web")
    clicks = models.PositiveIntegerField(default=0)
    impressions = models.PositiveIntegerField(default=0)
    ctr = models.FloatField(default=0.0, help_text="Percentage 0.0 to 100.0")
    avg_position = models.FloatField(
        null=True,
        blank=True,
        help_text="Always NULL for scope='generativeAi' (Google does not return average position).",
    )

    class Meta:
        db_table = "google_gsc_daily_metric"
        ordering = ["metric_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "mapping", "metric_date", "scope", "search_type"],
                name="uniq_gsc_daily_metric_key",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "scope", "metric_date"], name="gsc_daily_biz_sc_dt_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.scope == self.SCOPE_GENAI:
            self.avg_position = None
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"GSC Daily [{self.scope}] {self.business_id} {self.metric_date}"


class SearchConsoleDimensionRow(models.Model):
    """Top Search Console dimension rows (queries/pages/countries/devices) for the synced window."""

    DIM_QUERY = "query"
    DIM_PAGE = "page"
    DIM_COUNTRY = "country"
    DIM_DEVICE = "device"
    DIM_CHOICES = [
        (DIM_QUERY, "Query"),
        (DIM_PAGE, "Page"),
        (DIM_COUNTRY, "Country"),
        (DIM_DEVICE, "Device"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="gsc_dimension_rows",
    )
    mapping = models.ForeignKey(
        SearchConsolePropertyMapping,
        on_delete=models.CASCADE,
        related_name="dimension_rows",
    )
    scope = models.CharField(
        max_length=24,
        choices=SearchConsoleDailyMetric.SCOPE_CHOICES,
        default=SearchConsoleDailyMetric.SCOPE_OVERALL,
        db_index=True,
    )
    search_type = models.CharField(max_length=24, default="web")
    dimension_type = models.CharField(max_length=24, choices=DIM_CHOICES, db_index=True)
    dimension_value = models.CharField(max_length=1000)
    start_date = models.DateField()
    end_date = models.DateField()
    clicks = models.PositiveIntegerField(default=0)
    impressions = models.PositiveIntegerField(default=0)
    ctr = models.FloatField(default=0.0, help_text="Percentage 0.0 to 100.0")
    avg_position = models.FloatField(
        null=True,
        blank=True,
        help_text="Always NULL for scope='generativeAi'.",
    )
    is_truncated = models.BooleanField(default=False)
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "google_gsc_dimension_row"
        ordering = ["-impressions", "-clicks", "dimension_value"]
        indexes = [
            models.Index(
                fields=["business", "scope", "dimension_type", "-impressions"],
                name="gsc_dim_biz_sc_tp_imp_idx",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.scope == SearchConsoleDailyMetric.SCOPE_GENAI:
            self.avg_position = None
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"GSC [{self.scope}:{self.dimension_type}] {self.dimension_value[:60]}"


class BusinessProfileLocationMapping(models.Model):
    """Read-only mapping from one GEO Business to one Google Business Profile location."""

    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="gbp_mapping",
    )
    connection = models.ForeignKey(
        GoogleOAuthConnection,
        on_delete=models.CASCADE,
        related_name="gbp_mappings",
    )
    account_name = models.CharField(max_length=200)
    account_display_name = models.CharField(max_length=255, blank=True)
    location_name = models.CharField(max_length=200)
    location_title = models.CharField(max_length=255, blank=True)
    primary_category = models.CharField(max_length=200, blank=True)
    additional_categories = models.JSONField(default=list, blank=True)
    storefront_address = models.JSONField(default=dict, blank=True)
    phone_number = models.CharField(max_length=64, blank=True)
    website_uri = models.CharField(max_length=500, blank=True)
    regular_hours = models.JSONField(default=dict, blank=True)
    service_items = models.JSONField(default=list, blank=True)
    profile_description = models.TextField(blank=True)
    profile_metadata = models.JSONField(default=dict, blank=True)
    completeness_score = models.FloatField(null=True, blank=True)
    completeness_details = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_status = models.CharField(max_length=24, default="never")
    last_sync_error = models.TextField(blank=True)
    data_start_date = models.DateField(null=True, blank=True)
    data_end_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "google_gbp_location_mapping"

    def formatted_address(self) -> str:
        addr = self.storefront_address or {}
        if not isinstance(addr, dict):
            return ""
        parts: list[str] = []
        lines = addr.get("addressLines") or []
        if isinstance(lines, list):
            parts.extend([str(line).strip() for line in lines if str(line).strip()])
        for key in ("locality", "administrativeArea", "postalCode", "regionCode"):
            val = str(addr.get(key) or "").strip()
            if val:
                parts.append(val)
        return ", ".join(parts)

    def __str__(self) -> str:
        return f"GBP {self.business.name} -> {self.location_title or self.location_name}"


class BusinessProfileDailyMetric(models.Model):
    """Daily GBP performance metric from `locations.fetchMultiDailyMetricsTimeSeries`.

    `value=None` explicitly means Google did not return a value for that date/metric.
    `value=0` explicitly means Google returned zero activity.
    """

    METRIC_DESKTOP_MAPS = "BUSINESS_IMPRESSIONS_DESKTOP_MAPS"
    METRIC_DESKTOP_SEARCH = "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH"
    METRIC_MOBILE_MAPS = "BUSINESS_IMPRESSIONS_MOBILE_MAPS"
    METRIC_MOBILE_SEARCH = "BUSINESS_IMPRESSIONS_MOBILE_SEARCH"
    METRIC_WEBSITE_CLICKS = "WEBSITE_CLICKS"
    METRIC_CALL_CLICKS = "CALL_CLICKS"
    METRIC_DIRECTION_REQUESTS = "BUSINESS_DIRECTION_REQUESTS"
    METRIC_BOOKINGS = "BUSINESS_BOOKINGS"
    METRIC_FOOD_ORDERS = "BUSINESS_FOOD_ORDERS"
    METRIC_FOOD_MENU_CLICKS = "BUSINESS_FOOD_MENU_CLICKS"

    METRIC_CHOICES = [
        (METRIC_DESKTOP_MAPS, "Desktop Maps Impressions"),
        (METRIC_DESKTOP_SEARCH, "Desktop Search Impressions"),
        (METRIC_MOBILE_MAPS, "Mobile Maps Impressions"),
        (METRIC_MOBILE_SEARCH, "Mobile Search Impressions"),
        (METRIC_WEBSITE_CLICKS, "Website Clicks"),
        (METRIC_CALL_CLICKS, "Call Clicks"),
        (METRIC_DIRECTION_REQUESTS, "Direction Requests"),
        (METRIC_BOOKINGS, "Bookings"),
        (METRIC_FOOD_ORDERS, "Food Orders"),
        (METRIC_FOOD_MENU_CLICKS, "Food Menu Clicks"),
    ]

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="gbp_daily_metrics",
    )
    mapping = models.ForeignKey(
        BusinessProfileLocationMapping,
        on_delete=models.CASCADE,
        related_name="daily_metrics",
    )
    metric_date = models.DateField(db_index=True)
    metric_type = models.CharField(max_length=64, choices=METRIC_CHOICES, db_index=True)
    value = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "google_gbp_daily_metric"
        ordering = ["metric_date", "metric_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "mapping", "metric_date", "metric_type"],
                name="uniq_gbp_daily_metric_key",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "metric_type", "metric_date"], name="gbp_daily_biz_mt_dt_idx"),
        ]

    def __str__(self) -> str:
        return f"GBP {self.business_id} {self.metric_date} {self.metric_type}={self.value}"


class BusinessProfileKeywordMetric(models.Model):
    """Monthly search keyword impressions from `locations.searchkeywords.impressions.monthly.list`."""

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="gbp_keyword_metrics",
    )
    mapping = models.ForeignKey(
        BusinessProfileLocationMapping,
        on_delete=models.CASCADE,
        related_name="keyword_metrics",
    )
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    keyword = models.CharField(max_length=500)
    impressions_value = models.IntegerField(null=True, blank=True)
    impressions_threshold = models.IntegerField(
        null=True,
        blank=True,
        help_text="Populated when Google anonymizes counts below a threshold (e.g. '<15').",
    )
    synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "google_gbp_keyword_metric"
        ordering = ["-year", "-month", "-impressions_value", "keyword"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "mapping", "year", "month", "keyword"],
                name="uniq_gbp_kw_metric_key",
            ),
        ]

    @property
    def display_impressions(self) -> str:
        if self.impressions_value is not None:
            return str(self.impressions_value)
        if self.impressions_threshold is not None:
            return f"<{self.impressions_threshold}"
        return "Not returned"

    def __str__(self) -> str:
        return f"GBP KW {self.year}-{self.month:02d} {self.keyword[:40]}"
