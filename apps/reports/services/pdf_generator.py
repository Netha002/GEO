"""WeasyPrint PDF generator for Monthly GEO Reports."""
from __future__ import annotations

import logging
from django.core.files.base import ContentFile
from django.template.loader import render_to_string
from django.utils import timezone

from apps.businesses.models import Business
from apps.reports.models import MonthlyReport
from apps.reports.services.report_builder import build_monthly_report_payload

logger = logging.getLogger(__name__)


def render_report_html(payload: dict) -> str:
    """Render the Monthly GEO report HTML using Django templates."""
    return render_to_string("reports/pdf_report.html", {"report": payload})


def html_to_pdf_bytes(html_content: str) -> bytes:
    """Convert rendered HTML + inline SVG charts into PDF bytes using WeasyPrint.

    Uses the in-process `weasyprint` library by default. If `WEASYPRINT_BINARY` is
    explicitly configured (for example, the official WeasyPrint Windows standalone
    binary on hosts without system GTK3/Pango DLLs), invokes that binary safely via
    temporary files.
    """
    import os
    import subprocess
    import tempfile
    from pathlib import Path
    from django.conf import settings

    weasy_bin = (
        getattr(settings, "WEASYPRINT_BINARY", "") or os.getenv("WEASYPRINT_BINARY", "")
    ).strip()
    if weasy_bin:
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "report.html"
            out_path = Path(tmpdir) / "report.pdf"
            in_path.write_text(html_content, encoding="utf-8")
            subprocess.run(
                [weasy_bin, str(in_path), str(out_path)],
                check=True,
                capture_output=True,
                timeout=60,
            )
            return out_path.read_bytes()

    from weasyprint import HTML

    return HTML(string=html_content).write_pdf()


def generate_monthly_pdf_report(
    business: Business,
    year: int,
    month: int,
    *,
    generated_by=None,
) -> MonthlyReport:
    """Build factual monthly payload, generate PDF via WeasyPrint, and store protected MonthlyReport record."""
    period_start, period_end = MonthlyReport.month_bounds(year, month)
    report, _ = MonthlyReport.objects.get_or_create(
        business=business,
        report_year=year,
        report_month=month,
        defaults={
            "period_start": period_start,
            "period_end": period_end,
            "status": MonthlyReport.STATUS_PENDING,
            "generated_by": generated_by,
        },
    )

    try:
        payload = build_monthly_report_payload(business, year, month)
        html_str = render_report_html(payload)
        pdf_bytes = html_to_pdf_bytes(html_str)

        filename = f"geo-report-{business.id}-{year}-{month:02d}.pdf"
        if report.pdf_file:
            report.pdf_file.delete(save=False)
        report.pdf_file.save(filename, ContentFile(pdf_bytes), save=False)

        # Strip heavy inline SVGs from JSONB summary_data if desired, keeping structured metrics
        stored_summary = dict(payload)
        report.summary_data = stored_summary
        report.methodology_version = payload["methodology_version"]
        report.status = MonthlyReport.STATUS_GENERATED
        report.generated_at = timezone.now()
        report.generated_by = generated_by
        report.error_message = ""
        report.save()
        return report
    except Exception as exc:
        logger.exception("Failed generating Monthly PDF Report for business %s (%s-%s)", business.id, year, month)
        report.status = MonthlyReport.STATUS_FAILED
        report.error_message = str(exc)[:1500]
        report.save(update_fields=["status", "error_message"])
        raise
