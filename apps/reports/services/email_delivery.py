"""Monthly GEO PDF report email delivery using a safe 3-phase outbox pattern.

Guarantees:
- Never sends SMTP traffic while holding a database transaction or row lock.
- Never hardcodes SMTP credentials or recipient email addresses.
- Checks business-level `monthly_pdf_reports` entitlement before sending automated emails.
- Uses best-effort idempotency (`not_sent` -> `sending` -> `sent` / `failed` / `skipped`) with
  stale-claim recovery so crashed workers do not leave emails stuck forever.
  (Note: SMTP does not support distributed transactions, so delivery is safe at-least-once/idempotent
  best-effort rather than mathematically guaranteed exactly-once.)
- Never deletes or fails a generated PDF report when email delivery fails.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from apps.accounts.plans import PlanLimitError, check_report_access
from apps.reports.models import MonthlyReport

logger = logging.getLogger(__name__)

EMAIL_CLAIM_TIMEOUT_SECONDS = 300
MAX_EMAIL_ATTEMPTS = 3


def resolve_report_recipient(business) -> str:
    """Resolve the recipient address from business contact_email or owner account email."""
    contact = (getattr(business, "contact_email", "") or "").strip()
    if contact:
        return contact
    owner = getattr(business, "owner", None)
    return (getattr(owner, "email", "") or "").strip()


def build_report_download_url(report: MonthlyReport) -> str:
    base_url = (getattr(settings, "SITE_BASE_URL", "http://localhost:8000") or "").rstrip("/")
    path = reverse("reports:download", args=[report.business_id, report.id])
    return f"{base_url}{path}"


def _claim_email_for_send(report_id: int, *, force: bool = False) -> tuple[MonthlyReport, dict | None]:
    """Phase 1 (short DB transaction): validate state & atomically claim email for sending."""
    now = timezone.now()
    stale_before = now - timedelta(seconds=EMAIL_CLAIM_TIMEOUT_SECONDS)
    with transaction.atomic():
        locked = (
            MonthlyReport.objects.select_for_update(of=("self",))
            .select_related("business__owner")
            .get(pk=report_id)
        )
        if locked.status != MonthlyReport.STATUS_GENERATED:
            locked.email_status = MonthlyReport.EMAIL_SKIPPED
            locked.email_claimed_at = None
            locked.email_error = "Report PDF has not been generated yet."
            locked.save(update_fields=["email_status", "email_claimed_at", "email_error"])
            return locked, None

        if locked.email_status == MonthlyReport.EMAIL_SENT and not force:
            logger.info("Skipping duplicate email send for MonthlyReport %s (already sent).", locked.id)
            return locked, None

        if (
            locked.email_status == MonthlyReport.EMAIL_SENDING
            and locked.email_claimed_at
            and locked.email_claimed_at > stale_before
            and not force
        ):
            logger.info("MonthlyReport %s email is currently claimed by another worker.", locked.id)
            return locked, None

        business = locked.business
        if not force:
            try:
                check_report_access(business)
            except PlanLimitError as exc:
                locked.email_status = MonthlyReport.EMAIL_SKIPPED
                locked.email_claimed_at = None
                locked.email_error = f"Plan entitlement restriction: {exc}"[:1000]
                locked.save(update_fields=["email_status", "email_claimed_at", "email_error"])
                return locked, None

        owner_profile = getattr(business.owner, "profile", None)
        if owner_profile is not None and not owner_profile.receive_monthly_reports and not force:
            locked.email_status = MonthlyReport.EMAIL_SKIPPED
            locked.email_claimed_at = None
            locked.email_error = "Customer opted out of automated monthly report emails."
            locked.save(update_fields=["email_status", "email_claimed_at", "email_error"])
            return locked, None

        recipient = resolve_report_recipient(business)
        if not recipient:
            locked.email_status = MonthlyReport.EMAIL_FAILED
            locked.email_recipient = ""
            locked.email_claimed_at = None
            locked.email_error = "No recipient email configured on business or owner account."
            locked.save(update_fields=["email_status", "email_recipient", "email_claimed_at", "email_error"])
            return locked, None

        # Mark sending & release DB lock before any network I/O
        MonthlyReport.objects.filter(pk=locked.id).update(
            email_status=MonthlyReport.EMAIL_SENDING,
            email_recipient=recipient,
            email_claimed_at=now,
            email_attempts=F("email_attempts") + 1,
        )
        locked.refresh_from_db()

        pdf_bytes = None
        pdf_filename = f"GEO-Report-{business.normalized_domain or business.id}-{locked.report_year}-{locked.report_month:02d}.pdf"
        if locked.pdf_file:
            try:
                with locked.pdf_file.open("rb") as fh:
                    pdf_bytes = fh.read()
            except Exception as attach_exc:
                logger.warning(
                    "Could not read PDF bytes for MonthlyReport %s; sending portal link only: %s",
                    locked.id,
                    attach_exc,
                )

        payload = {
            "recipient": recipient,
            "subject": f"Monthly GEO Visibility Report — {business.name} ({locked.period_label})",
            "business_name": business.name,
            "period_label": locked.period_label,
            "exec_summary": (locked.summary_data or {}).get("executive_summary") or "",
            "download_url": build_report_download_url(locked),
            "pdf_bytes": pdf_bytes,
            "pdf_filename": pdf_filename,
        }
        return locked, payload


def _record_email_outcome(report_id: int, *, sent: bool, error: str = "") -> MonthlyReport:
    """Phase 3 (short DB transaction): persist final email delivery outcome after SMTP completes."""
    now = timezone.now()
    with transaction.atomic():
        locked = MonthlyReport.objects.select_for_update().get(pk=report_id)
        if sent:
            locked.email_status = MonthlyReport.EMAIL_SENT
            locked.email_sent_at = now
            locked.email_claimed_at = None
            locked.email_error = ""
            locked.save(update_fields=["email_status", "email_sent_at", "email_claimed_at", "email_error"])
        else:
            locked.email_status = MonthlyReport.EMAIL_FAILED
            locked.email_claimed_at = None
            locked.email_error = (error or "")[:1000]
            locked.save(update_fields=["email_status", "email_claimed_at", "email_error"])
        return locked


def send_monthly_report_email(
    report: MonthlyReport,
    *,
    force: bool = False,
) -> MonthlyReport:
    """Deliver a generated MonthlyReport PDF outside any DB transaction using 3-phase outbox semantics."""
    claimed_report, payload = _claim_email_for_send(report.pk, force=force)
    if payload is None:
        return claimed_report

    # Phase 2: Network SMTP send strictly outside any DB transaction or lock
    body_lines = [
        "Hello,",
        "",
        f"Your Monthly GEO AI Visibility Report for {payload['business_name']} ({payload['period_label']}) is ready.",
        "",
    ]
    if payload["exec_summary"]:
        body_lines.extend([payload["exec_summary"], ""])
    body_lines.extend([
        f"Authenticated portal download: {payload['download_url']}",
        "",
        "— GEO Intelligence Platform",
    ])

    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@geointelligence.local")
    message = EmailMessage(
        subject=payload["subject"],
        body="\n".join(body_lines),
        from_email=from_email,
        to=[payload["recipient"]],
    )
    if payload["pdf_bytes"]:
        message.attach(payload["pdf_filename"], payload["pdf_bytes"], "application/pdf")

    try:
        message.send(fail_silently=False)
    except Exception as exc:
        logger.exception("Failed emailing MonthlyReport %s to %s: %s", report.pk, payload["recipient"], exc)
        return _record_email_outcome(report.pk, sent=False, error=str(exc))

    return _record_email_outcome(report.pk, sent=True)
