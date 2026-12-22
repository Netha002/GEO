"""Monthly GEO PDF report storage and metadata."""
from __future__ import annotations

import calendar
from datetime import date
from django.conf import settings
from django.db import models

from apps.businesses.models import Business


def report_upload_path(instance: "MonthlyReport", filename: str) -> str:
    return f"reports/tenant_{instance.business.owner_id}/business_{instance.business_id}/{filename}"


class MonthlyReport(models.Model):
    """Generated monthly PDF report tied to real stored monitoring results."""

    STATUS_PENDING = "pending"
    STATUS_GENERATED = "generated"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_GENERATED, "Generated"),
        (STATUS_FAILED, "Failed"),
    ]

    EMAIL_NOT_SENT = "not_sent"
    EMAIL_SENDING = "sending"
    EMAIL_SENT = "sent"
    EMAIL_FAILED = "failed"
    EMAIL_SKIPPED = "skipped"
    EMAIL_STATUS_CHOICES = [
        (EMAIL_NOT_SENT, "Not Sent"),
        (EMAIL_SENDING, "Sending"),
        (EMAIL_SENT, "Sent"),
        (EMAIL_FAILED, "Failed"),
        (EMAIL_SKIPPED, "Skipped"),
    ]

    business = models.ForeignKey(Business, on_delete=models.CASCADE, related_name="monthly_reports")
    report_year = models.PositiveSmallIntegerField()
    report_month = models.PositiveSmallIntegerField()
    period_start = models.DateField()
    period_end = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING)
    methodology_version = models.CharField(max_length=32, default="1.0.0")
    summary_data = models.JSONField(default=dict, blank=True)
    pdf_file = models.FileField(upload_to=report_upload_path, blank=True, null=True)
    generated_at = models.DateTimeField(null=True, blank=True)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="generated_reports",
    )
    email_status = models.CharField(
        max_length=20,
        choices=EMAIL_STATUS_CHOICES,
        default=EMAIL_NOT_SENT,
        db_index=True,
    )
    email_recipient = models.EmailField(blank=True)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    email_claimed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when a worker claimed this report email outside the DB transaction.",
    )
    email_attempts = models.PositiveSmallIntegerField(default=0)
    email_error = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "reports_monthly_report"
        ordering = ["-report_year", "-report_month", "-generated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["business", "report_year", "report_month"],
                name="uniq_business_monthly_report",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "-report_year", "-report_month"], name="reports_mon_busines_ym_idx"),
        ]

    @property
    def period_label(self) -> str:
        month_name = calendar.month_name[self.report_month] if 1 <= self.report_month <= 12 else str(self.report_month)
        return f"{month_name} {self.report_year}"

    @staticmethod
    def month_bounds(year: int, month: int) -> tuple[date, date]:
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, 1), date(year, month, last_day)

    def __str__(self) -> str:
        return f"{self.business.name} - {self.period_label}"
