"""Monitoring execution, live HTMX progress tracking, schedule management, and history views."""
import logging
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import (
    PlanLimitError,
    check_allowed_platforms,
    check_monitoring_frequency,
    get_plan_limits,
)
from apps.businesses.mixins import get_tenant_business
from apps.monitoring.forms import MonitoringScheduleForm, StartMonitoringForm
from apps.monitoring.models import MonitoringRun, MonitoringSchedule, ProviderExecution
from apps.monitoring.services.monitoring_orchestrator import (
    create_monitoring_run,
    run_monitoring_synchronously,
)
from apps.monitoring.tasks import execute_monitoring_run_task

logger = logging.getLogger(__name__)


@customer_required
def execution_center(request, business_id: int):
    """Manual monitoring trigger screen and weekly schedule settings."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    schedule, _ = MonitoringSchedule.objects.get_or_create(business=business)
    current_version = business.prompt_set_versions.filter(is_approved=True, is_current=True).first()
    active_prompts_count = business.geo_prompts.filter(is_active=True).count()
    latest_run = business.monitoring_runs.select_related("prompt_set_version").first()
    recent_runs = business.monitoring_runs.select_related("prompt_set_version")[:5]

    return render(
        request,
        "monitoring/execution.html",
        {
            "business": business,
            "schedule": schedule,
            "current_version": current_version,
            "active_prompts_count": active_prompts_count,
            "latest_run": latest_run,
            "recent_runs": recent_runs,
            "start_form": StartMonitoringForm(),
            "schedule_form": MonitoringScheduleForm(instance=schedule),
        },
    )


@customer_required
@require_POST
def start_monitoring(request, business_id: int):
    """Start a tenant-authorized manual monitoring run (async via Celery or sync fallback)."""
    business = get_tenant_business(request.user, business_id)
    form = StartMonitoringForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please select at least one AI platform.")
        return redirect("monitoring:execution", business_id=business.id)

    platforms = form.cleaned_data["platforms"]
    notes = form.cleaned_data.get("notes", "")
    run_async = form.cleaned_data.get("run_async", False)

    try:
        run = create_monitoring_run(
            business=business,
            triggered_by=request.user,
            trigger_type=MonitoringRun.TRIGGER_MANUAL,
            platforms=platforms,
            notes=notes,
        )
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return redirect("monitoring:execution", business_id=business.id)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("prompts:list", business_id=business.id)

    if run_async:
        try:
            execute_monitoring_run_task.delay(run.id)
            messages.success(
                request,
                f"Monitoring Run #{run.id} queued ({run.planned_executions} planned executions). Progress updates automatically.",
            )
            return redirect("monitoring:run_detail", business_id=business.id, run_id=run.id)
        except Exception as exc:
            logger.warning("Celery broker unavailable; executing Run #%s synchronously: %s", run.id, exc)
            messages.info(request, "Background worker unavailable; executed run directly.")

    run = run_monitoring_synchronously(run)
    messages.success(
        request,
        f"Monitoring Run #{run.id} finished ({run.completed_executions} succeeded, {run.failed_executions} failed).",
    )
    return redirect("monitoring:run_detail", business_id=business.id, run_id=run.id)


@customer_required
@require_POST
def update_schedule(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    schedule, _ = MonitoringSchedule.objects.get_or_create(business=business)
    form = MonitoringScheduleForm(request.POST, instance=schedule)
    if form.is_valid():
        sched = form.save(commit=False)
        try:
            check_allowed_platforms(request.user, sched.enabled_platforms, business=business)
            check_monitoring_frequency(request.user, sched.frequency_days, business=business)
        except PlanLimitError as exc:
            messages.error(request, str(exc))
            return redirect("monitoring:execution", business_id=business.id)
        sched.next_run_at = sched.compute_next_run() if sched.is_enabled else None
        sched.save()
        messages.success(request, "Weekly monitoring schedule updated.")
    else:
        messages.error(request, "Please correct the errors in the schedule form.")
    return redirect("monitoring:execution", business_id=business.id)


@customer_required
def run_history(request, business_id: int):
    """Paginated monitoring run history with backend historical_data_access enforcement."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    limits = get_plan_limits(request.user, business=business)
    if not limits.historical_data_access:
        return render(
            request,
            "components/forbidden.html",
            {
                "error_message": (
                    f"Historical monitoring history is not enabled for your {limits.plan_name} plan "
                    f"({limits.subscription_status}). You may still view your latest run from the Overview Dashboard."
                )
            },
            status=403,
        )

    status_filter = (request.GET.get("status") or "").strip()
    trigger_filter = (request.GET.get("trigger") or "").strip()

    qs = business.monitoring_runs.select_related("prompt_set_version", "triggered_by").prefetch_related("weekly_metrics")
    if status_filter:
        qs = qs.filter(status=status_filter)
    if trigger_filter:
        qs = qs.filter(trigger_type=trigger_filter)

    page_obj = Paginator(qs, 15).get_page(request.GET.get("page"))

    # Attach overall WeeklyMetric snapshot to each run for table display
    for run in page_obj.object_list:
        run.overall_metric = next((m for m in run.weekly_metrics.all() if m.platform == "overall"), None)

    return render(
        request,
        "monitoring/history.html",
        {
            "business": business,
            "page_obj": page_obj,
            "status_filter": status_filter,
            "trigger_filter": trigger_filter,
            "status_choices": MonitoringRun.STATUS_CHOICES,
            "trigger_choices": MonitoringRun.TRIGGER_CHOICES,
        },
    )


@customer_required
def run_detail(request, business_id: int, run_id: int):
    business = get_tenant_business(request.user, business_id)
    run = get_object_or_404(
        MonitoringRun.objects.select_related("prompt_set_version", "triggered_by"),
        pk=run_id,
        business=business,
    )
    limits = get_plan_limits(request.user, business=business)
    if not limits.historical_data_access:
        latest_run = business.monitoring_runs.order_by("-started_at").first()
        if latest_run and run.id != latest_run.id:
            return render(
                request,
                "components/forbidden.html",
                {
                    "error_message": (
                        f"Access to historical monitoring runs is not enabled on your {limits.plan_name} plan. "
                        "Only your latest monitoring run is accessible."
                    )
                },
                status=403,
            )
    executions = (
        run.executions.select_related("prompt", "ai_response")
        .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
        .order_by("id")
    )
    metrics_by_platform = {m.platform: m for m in run.weekly_metrics.all()}
    return render(
        request,
        "monitoring/run_detail.html",
        {
            "business": business,
            "run": run,
            "executions": executions,
            "metrics_by_platform": metrics_by_platform,
        },
    )


@customer_required
def run_progress_partial(request, business_id: int, run_id: int):
    """HTMX polling fragment displaying real-time monitoring run progress with historical access enforcement."""
    business = get_tenant_business(request.user, business_id)
    run = get_object_or_404(MonitoringRun, pk=run_id, business=business)
    limits = get_plan_limits(request.user, business=business)
    if not limits.historical_data_access:
        latest_run = business.monitoring_runs.order_by("-started_at").first()
        if latest_run and run.id != latest_run.id:
            return render(
                request,
                "components/forbidden.html",
                {
                    "error_message": (
                        f"Access to historical monitoring run progress is not enabled on your {limits.plan_name} plan. "
                        "Only your latest monitoring run is accessible."
                    )
                },
                status=403,
            )
    return render(request, "monitoring/run_progress_partial.html", {"business": business, "run": run})
