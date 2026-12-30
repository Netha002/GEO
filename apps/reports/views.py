"""Protected Monthly GEO PDF report list, generation, preview, and download views."""
import logging
import os
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import PlanLimitError, check_report_access

from apps.businesses.mixins import get_tenant_business
from apps.reports.forms import GenerateMonthlyReportForm
from apps.reports.models import MonthlyReport
from apps.reports.services.pdf_generator import generate_monthly_pdf_report

logger = logging.getLogger(__name__)


@customer_required
def report_list(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    qs = business.monthly_reports.select_related("generated_by").order_by("-report_year", "-report_month", "-id")
    page_obj = Paginator(qs, 12).get_page(request.GET.get("page"))
    return render(
        request,
        "reports/list.html",
        {
            "business": business,
            "page_obj": page_obj,
            "generate_form": GenerateMonthlyReportForm(),
        },
    )


@customer_required
@require_POST
def report_generate(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    try:
        check_report_access(business)
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return redirect("reports:list", business_id=business.id)
    form = GenerateMonthlyReportForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please select a valid reporting month and year.")
        return redirect("reports:list", business_id=business.id)

    year = int(form.cleaned_data["report_year"])
    month = int(form.cleaned_data["report_month"])
    try:
        report = generate_monthly_pdf_report(business, year, month, generated_by=request.user)
        messages.success(request, f"Monthly GEO PDF Report for {report.period_label} generated successfully.")
        return redirect("reports:detail", business_id=business.id, report_id=report.id)
    except Exception:
        logger.exception("Report generation failed in view for business %s (%s-%s)", business.id, year, month)
        messages.error(request, "Report generation failed. Please try again later or contact your administrator.")
        return redirect("reports:list", business_id=business.id)


@customer_required
def report_detail(request, business_id: int, report_id: int):
    business = get_tenant_business(request.user, business_id)
    report = get_object_or_404(MonthlyReport, pk=report_id, business=business)
    return render(
        request,
        "reports/detail.html",
        {
            "business": business,
            "report": report,
            "payload": report.summary_data or {},
        },
    )


@customer_required
def report_download(request, business_id: int, report_id: int):
    """Tenant-isolated protected PDF download endpoint with path containment verification."""
    business = get_tenant_business(request.user, business_id)
    report = get_object_or_404(MonthlyReport, pk=report_id, business=business)
    if not report.pdf_file:
        raise Http404("PDF file is not available for this report.")
    media_root = os.path.realpath(str(settings.MEDIA_ROOT))
    try:
        file_path = os.path.realpath(report.pdf_file.path)
    except (ValueError, NotImplementedError):
        file_path = ""
    if file_path and os.path.commonpath([media_root, file_path]) != media_root:
        raise Http404("Invalid report file path.")
    try:
        file_handle = report.pdf_file.open("rb")
    except (FileNotFoundError, OSError) as exc:
        raise Http404("PDF file could not be found on disk.") from exc
    filename = f"GEO-Report-{business.normalized_domain or business.id}-{report.report_year}-{report.report_month:02d}.pdf"
    response = FileResponse(
        file_handle,
        as_attachment=True,
        filename=filename,
        content_type="application/pdf",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response
