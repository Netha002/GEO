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
    abort_unqueued_monitoring_run,
    create_monitoring_run,
)
from apps.monitoring.services.provider_availability import (
    check_providers_enabled,
    get_selectable_providers,
)
from apps.monitoring.tasks import execute_monitoring_run_task
from apps.subscriptions.credit_services import estimate_run_credits
from config.rate_limit import check_rate_limit

logger = logging.getLogger(__name__)


@customer_required
def execution_center(request, business_id: int):
    """Redirect legacy Run Monitoring GET route to consolidated AI Visibility Schedule & History tab (404 first)."""
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?tab=schedule")


@customer_required
@require_POST
def start_monitoring(request, business_id: int):
    """Queue a tenant-authorized manual monitoring run via Celery (never runs AI inside HTTP requests)."""
    business = get_tenant_business(request.user, business_id)
    fallback_url = request.POST.get("next") or ""
    if not fallback_url.startswith("/") or fallback_url.startswith("//"):
        fallback_url = ""

    def _error_redirect(default_name, **kwargs):
        return redirect(fallback_url) if fallback_url else redirect(default_name, **kwargs)

    ok_user, retry_u = check_rate_limit("monitor_user", str(request.user.id), limit=20, window_seconds=3600)
    ok_biz, retry_b = check_rate_limit("monitor_biz", str(business.id), limit=10, window_seconds=600)
    if not ok_user or not ok_biz:
        retry_after = max(retry_u, retry_b)
        mins = max(1, (retry_after + 59) // 60)
        messages.error(request, f"Too many monitoring runs started recently. Please wait about {mins} minute(s) before starting another check.")
        return _error_redirect("monitoring:execution", business_id=business.id)
    form = StartMonitoringForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please select at least one AI platform.")
        return _error_redirect("monitoring:execution", business_id=business.id)

    platforms = form.cleaned_data["platforms"]
    notes = form.cleaned_data.get("notes", "")

    try:
        check_providers_enabled(platforms, require_effective=True)
        run = create_monitoring_run(
            business=business,
            triggered_by=request.user,
            trigger_type=MonitoringRun.TRIGGER_MANUAL,
            platforms=platforms,
            notes=notes,
        )
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return _error_redirect("monitoring:execution", business_id=business.id)
    except ValueError as exc:
        messages.error(request, str(exc))
        return _error_redirect("prompts:list", business_id=business.id)

    try:
        execute_monitoring_run_task.delay(run.id)
    except Exception as exc:
        logger.warning("Celery broker dispatch raised error for Run #%s: %s", run.id, exc)
        run, was_aborted = abort_unqueued_monitoring_run(
            run,
            reason=f"Background monitoring queue unavailable: {str(exc)[:300]}",
        )
        if not was_aborted:
            messages.info(
                request,
                f"Visibility Check #{run.id} is already running in the background. Progress updates automatically.",
            )
            return redirect("monitoring:run_detail", business_id=business.id, run_id=run.id)
        messages.error(
            request,
            "Our monitoring queue is temporarily unavailable. No credits were charged for this attempt. Please retry in a moment.",
        )
        return _error_redirect("monitoring:execution", business_id=business.id)

    messages.success(
        request,
        f"Visibility Check #{run.id} queued ({run.planned_executions} planned answer(s)). Progress updates automatically.",
    )
    return redirect("monitoring:run_detail", business_id=business.id, run_id=run.id)


@customer_required
@require_POST
def update_schedule(request, business_id: int):
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    schedule, _ = MonitoringSchedule.objects.get_or_create(business=business)
    limits = get_plan_limits(request.user, business=business)
    form = MonitoringScheduleForm(
        request.POST,
        instance=schedule,
        min_frequency_days=limits.min_frequency_days,
    )
    target_url = f"{reverse('dashboard:visibility', args=[business.id])}?tab=schedule"
    if form.is_valid():
        sched = form.save(commit=False)
        try:
            check_allowed_platforms(request.user, sched.enabled_platforms, business=business)
            check_providers_enabled(sched.enabled_platforms, require_effective=True)
            check_monitoring_frequency(request.user, sched.frequency_days, business=business)
        except PlanLimitError as exc:
            messages.error(request, str(exc))
            return redirect(target_url)
        profile = getattr(request.user, "profile", None)
        tz_name = (profile.timezone_name if profile and profile.timezone_name else "") or "Asia/Kolkata"
        # Respect explicit legacy run_hour_utc-only POSTs only when preferred_local_hour was omitted
        if "preferred_local_hour" in request.POST:
            sched.schedule_timezone = tz_name
        sched.next_run_at = sched.compute_next_run() if sched.is_enabled else None
        if sched.next_run_at is not None:
            sched.run_hour_utc = sched.next_run_at.hour
        sched.save()
        messages.success(request, "Monitoring schedule updated.")
    else:
        messages.error(request, "Please correct the errors in the schedule form.")
    return redirect(target_url)


@customer_required
def run_history(request, business_id: int):
    """Redirect legacy Monitoring History GET route to Schedule & History tab (404/403 enforced first)."""
    from django.urls import reverse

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
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?tab=schedule")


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
