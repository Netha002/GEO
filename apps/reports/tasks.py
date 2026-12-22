"""Celery tasks for automated monthly GEO PDF report generation and outbox email retries."""
from __future__ import annotations

import logging
from datetime import date, timedelta
from celery import shared_task
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import User as AppUser
from apps.accounts.plans import PlanLimitError, check_report_access
from apps.businesses.models import Business
from apps.reports.models import MonthlyReport
from apps.reports.services.email_delivery import (
    EMAIL_CLAIM_TIMEOUT_SECONDS,
    MAX_EMAIL_ATTEMPTS,
    send_monthly_report_email,
)
from apps.reports.services.pdf_generator import generate_monthly_pdf_report

logger = logging.getLogger(__name__)
User = get_user_model()


@shared_task
def generate_monthly_report_task(
    business_id: int,
    year: int,
    month: int,
    user_id: int | None = None,
    send_email: bool = True,
) -> dict:
    business = Business.objects.select_related("owner").get(pk=business_id)
    generated_by = User.objects.filter(pk=user_id).first() if user_id is not None else None
    is_admin_request = bool(generated_by and getattr(generated_by, "role", None) == AppUser.ROLE_ADMIN)

    if not is_admin_request:
        try:
            check_report_access(business)
        except PlanLimitError as exc:
            logger.info("Skipping report task for business %s (not entitled): %s", business.id, exc)
            return {
                "report_id": None,
                "status": "skipped_not_entitled",
                "reason": str(exc),
                "generated_by_id": generated_by.id if generated_by else None,
                "email_status": MonthlyReport.EMAIL_SKIPPED,
            }

    report = generate_monthly_pdf_report(business, year, month, generated_by=generated_by)
    if send_email:
        report = send_monthly_report_email(report, force=is_admin_request)
    return {
        "report_id": report.id,
        "status": report.status,
        "generated_by_id": report.generated_by_id,
        "email_status": report.email_status,
    }


@shared_task
def generate_scheduled_monthly_reports() -> dict:
    """Celery Beat task executed on the 1st of each month enforcing plan report entitlements."""
    today: date = timezone.localdate()
    if today.month == 1:
        target_year, target_month = today.year - 1, 12
    else:
        target_year, target_month = today.year, today.month - 1

    generated_ids = []
    emailed_ids = []
    email_failed_ids = []
    skipped_not_entitled = []
    failed_ids = []

    for business in Business.objects.select_related("owner").filter(is_active=True):
        # Strictly enforce active subscription + monthly_pdf_reports entitlement per business
        try:
            check_report_access(business)
        except PlanLimitError as exc:
            logger.info(
                "Skipping scheduled monthly PDF report for business %s (%s): %s",
                business.id,
                business.name,
                exc,
            )
            skipped_not_entitled.append(business.id)
            continue

        try:
            report = generate_monthly_pdf_report(business, target_year, target_month)
            generated_ids.append(report.id)
        except Exception as exc:
            logger.error("Monthly report failed for business %s: %s", business.id, exc)
            failed_ids.append(business.id)
            continue

        report = send_monthly_report_email(report)
        if report.email_status == report.EMAIL_SENT:
            emailed_ids.append(report.id)
        elif report.email_status == report.EMAIL_FAILED:
            email_failed_ids.append(report.id)

    return {
        "year": target_year,
        "month": target_month,
        "generated": generated_ids,
        "emailed": emailed_ids,
        "email_failed": email_failed_ids,
        "skipped_not_entitled": skipped_not_entitled,
        "failed": failed_ids,
    }


@shared_task
def retry_pending_report_emails() -> dict:
    """Outbox retry sweep for failed, unsent, or stale-claimed report emails within attempt limits."""
    stale_before = timezone.now() - timedelta(seconds=EMAIL_CLAIM_TIMEOUT_SECONDS)
    candidates = list(
        MonthlyReport.objects.filter(
            status=MonthlyReport.STATUS_GENERATED,
            email_attempts__lt=MAX_EMAIL_ATTEMPTS,
        ).filter(
            Q(email_status__in=[MonthlyReport.EMAIL_NOT_SENT, MonthlyReport.EMAIL_FAILED])
            | (Q(email_status=MonthlyReport.EMAIL_SENDING) & (Q(email_claimed_at__isnull=True) | Q(email_claimed_at__lte=stale_before)))
        )
    )
    sent_ids, failed_ids, skipped_ids = [], [], []
    for report in candidates:
        updated = send_monthly_report_email(report)
        if updated.email_status == MonthlyReport.EMAIL_SENT:
            sent_ids.append(updated.id)
        elif updated.email_status == MonthlyReport.EMAIL_FAILED:
            failed_ids.append(updated.id)
        else:
            skipped_ids.append(updated.id)
    return {"sent": sent_ids, "failed": failed_ids, "skipped": skipped_ids}
