"""Tests for monthly reporting payload aggregation, WeasyPrint PDF generation, and protected downloads."""
import pytest
from django.urls import reverse
from django.utils import timezone

from apps.monitoring.models import AIProviderSetting
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    run_monitoring_synchronously,
)
from apps.reports.models import MonthlyReport
from apps.reports.services.pdf_generator import generate_monthly_pdf_report


@pytest.mark.django_db
def test_monthly_report_pdf_generation_and_tenant_download_protection(client, customer_a, customer_b, business_a, tmp_path, settings):
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    settings.MEDIA_ROOT = tmp_path
    run = create_monitoring_run(business=business_a, triggered_by=customer_a, platforms=["openai", "gemini"])
    run_monitoring_synchronously(run, provider_mode="mock")

    today = timezone.localdate()
    report = generate_monthly_pdf_report(business_a, today.year, today.month, generated_by=customer_a)

    assert report.status == MonthlyReport.STATUS_GENERATED
    assert report.pdf_file
    pdf_bytes = report.pdf_file.open("rb").read()
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000

    # Owner can download
    client.force_login(customer_a)
    dl_url = reverse("reports:download", args=[business_a.id, report.id])
    ok_resp = client.get(dl_url)
    assert ok_resp.status_code == 200
    assert ok_resp["Content-Type"] == "application/pdf"

    # Another tenant CANNOT download
    client.force_login(customer_b)
    deny_resp = client.get(dl_url)
    assert deny_resp.status_code == 404
