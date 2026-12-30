"""Admin Portal views for AI Usage, Provider Pricing, Budgets, Emergency Controls & Alerts."""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.accounts.permissions import admin_required
from apps.accounts.plans import get_plan_limits
from apps.admin_portal.forms import (
    PlatformBudgetConfigForm,
    ProviderPricingForm,
    UsageLogAdjustmentForm,
)
from apps.monitoring.models import APIUsageLog, CostAlert, MonitoringRun, ProviderExecution, ProviderPricing
from apps.monitoring.services.cost_tracking import (
    _monthly_usage_aggregates,
    _safe_tz,
    adjust_usage_log,
    current_billing_period_bounds,
    get_budget_config,
    usd_to_inr,
)
from apps.monitoring.services.provider_availability import (
    SUPPORTED_PROVIDERS,
    get_all_provider_statuses,
    set_provider_enabled,
)
from apps.subscriptions.models import AdminAuditLog
from apps.subscriptions.services import get_client_ip, log_admin_action


def _safe_csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


@admin_required
def ai_usage_overview(request):
    """Overview of monthly OpenAI/Gemini AI usage, estimated costs, budgets, charts & alerts."""
    cfg = get_budget_config()
    start, end, period_key = current_billing_period_bounds(tz_name=cfg.billing_timezone)

    overall = _monthly_usage_aggregates(start=start, end=end)
    openai = _monthly_usage_aggregates(platform="openai", start=start, end=end)
    gemini = _monthly_usage_aggregates(platform="gemini", start=start, end=end)

    def _util(spent: Decimal, budget: Decimal | None):
        if budget is None or budget <= Decimal("0"):
            return None, None
        rem = max(Decimal("0.00"), budget - spent)
        pct = round(float((spent / budget) * Decimal("100")), 1)
        return rem, pct

    oa_rem, oa_pct = _util(openai["total_cost_usd"], cfg.monthly_openai_budget_usd)
    gm_rem, gm_pct = _util(gemini["total_cost_usd"], cfg.monthly_gemini_budget_usd)
    cb_rem, cb_pct = _util(overall["total_cost_usd"], cfg.monthly_combined_budget_usd)

    # 6-month OpenAI vs Gemini trend chart
    tz = _safe_tz(cfg.billing_timezone)
    cur_date = timezone.localtime(timezone.now(), tz).date().replace(day=1)
    y, m = cur_date.year, cur_date.month
    months = []
    for _ in range(6):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()

    chart_labels, oa_costs, gm_costs, oa_reqs, gm_reqs = [], [], [], [], []
    for yr, mo in months:
        ms = timezone.make_aware(datetime(yr, mo, 1, 0, 0, 0), tz)
        me = timezone.make_aware(datetime(yr + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 1, 0, 0, 0), tz)
        moa = _monthly_usage_aggregates(platform="openai", start=ms, end=me)
        mgm = _monthly_usage_aggregates(platform="gemini", start=ms, end=me)
        chart_labels.append(date(yr, mo, 1).strftime("%b %Y"))
        oa_costs.append(float(moa["total_cost_usd"]))
        gm_costs.append(float(mgm["total_cost_usd"]))
        oa_reqs.append(moa["requests"])
        gm_reqs.append(mgm["requests"])

    alerts = list(CostAlert.objects.filter(is_acknowledged=False).select_related("customer", "business")[:12])
    placeholder_pricing_count = ProviderPricing.objects.filter(is_active=True, is_placeholder=True).count()
    recent_logs = list(
        APIUsageLog.objects.select_related("customer", "business", "monitoring_run")[:15]
    )

    return render(
        request,
        "admin_portal/ai_usage_overview.html",
        {
            "active_tab": "overview",
            "cfg": cfg,
            "period_key": period_key,
            "overall": overall,
            "openai": openai,
            "gemini": gemini,
            "overall_inr": usd_to_inr(overall["total_cost_usd"], cfg.usd_to_inr_rate),
            "openai_inr": usd_to_inr(openai["total_cost_usd"], cfg.usd_to_inr_rate),
            "gemini_inr": usd_to_inr(gemini["total_cost_usd"], cfg.usd_to_inr_rate),
            "oa_rem": oa_rem,
            "oa_pct": oa_pct,
            "gm_rem": gm_rem,
            "gm_pct": gm_pct,
            "cb_rem": cb_rem,
            "cb_pct": cb_pct,
            "alerts": alerts,
            "placeholder_pricing_count": placeholder_pricing_count,
            "recent_logs": recent_logs,
            "chart_payload": {
                "labels": chart_labels,
                "openai_costs": oa_costs,
                "gemini_costs": gm_costs,
                "openai_requests": oa_reqs,
                "gemini_requests": gm_reqs,
            },
        },
    )


def _build_customer_cost_rows(request):
    cfg = get_budget_config()
    q = (request.GET.get("q") or "").strip()
    platform_filter = (request.GET.get("platform") or "").strip().lower()
    sort_by = (request.GET.get("sort") or "cost_desc").strip()
    date_from = _parse_date(request.GET.get("date_from", ""))
    date_to = _parse_date(request.GET.get("date_to", ""))
    tz = _safe_tz(cfg.billing_timezone)

    if date_from:
        start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    else:
        start, _, _ = current_billing_period_bounds(tz_name=cfg.billing_timezone)
    if date_to:
        end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), tz)
    else:
        _, end, _ = current_billing_period_bounds(tz_name=cfg.billing_timezone)

    cust_qs = User.objects.filter(role=User.ROLE_CUSTOMER).select_related("profile").annotate(
        biz_count=Count("businesses", distinct=True)
    ).order_by("email", "id")
    if q:
        cust_qs = cust_qs.filter(
            Q(username__icontains=q)
            | Q(email__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(profile__company_name__icontains=q)
        )

    rows = []
    for u in cust_qs:
        oa = _monthly_usage_aggregates(customer=u, platform="openai", start=start, end=end)
        gm = _monthly_usage_aggregates(customer=u, platform="gemini", start=start, end=end)
        all_agg = _monthly_usage_aggregates(
            customer=u,
            platform=platform_filter if platform_filter in ("openai", "gemini") else None,
            start=start,
            end=end,
        )
        if platform_filter == "openai" and oa["requests"] == 0:
            continue
        if platform_filter == "gemini" and gm["requests"] == 0:
            continue
        runs_cnt = MonitoringRun.objects.filter(business__owner=u, started_at__gte=start, started_at__lt=end).count()
        limits = get_plan_limits(u)
        exec_used = ProviderExecution.objects.filter(
            monitoring_run__business__owner=u,
            monitoring_run__started_at__gte=start,
            monitoring_run__started_at__lt=end,
        ).count()
        util_pct = (
            round((exec_used / limits.max_monthly_executions) * 100.0, 1)
            if limits.max_monthly_executions > 0
            else None
        )
        rows.append(
            {
                "customer": u,
                "biz_count": u.biz_count,
                "runs": runs_cnt,
                "openai_requests": oa["requests"],
                "gemini_requests": gm["requests"],
                "total_tokens": all_agg["total_tokens"],
                "search_actions": all_agg["search_actions"],
                "openai_cost_usd": oa["total_cost_usd"],
                "gemini_cost_usd": gm["total_cost_usd"],
                "total_cost_usd": all_agg["total_cost_usd"],
                "total_cost_inr": usd_to_inr(all_agg["total_cost_usd"], cfg.usd_to_inr_rate),
                "exec_used": exec_used,
                "exec_limit": limits.max_monthly_executions,
                "util_pct": util_pct,
                "plan_name": limits.plan_name,
            }
        )

    if sort_by == "name":
        rows.sort(key=lambda r: (r["customer"].display_name.lower(), r["customer"].id))
    elif sort_by == "tokens_desc":
        rows.sort(key=lambda r: (-r["total_tokens"], r["customer"].id))
    elif sort_by == "util_desc":
        rows.sort(key=lambda r: (-(r["util_pct"] or 0.0), r["customer"].id))
    else:
        rows.sort(key=lambda r: (-r["total_cost_usd"], -r["total_tokens"], r["customer"].id))

    return rows, cfg, q, platform_filter, sort_by


@admin_required
def ai_usage_customers(request):
    rows, cfg, q, platform_filter, sort_by = _build_customer_cost_rows(request)
    page_obj = Paginator(rows, 15).get_page(request.GET.get("page"))
    return render(
        request,
        "admin_portal/ai_usage_customers.html",
        {
            "active_tab": "customers",
            "cfg": cfg,
            "page_obj": page_obj,
            "query": q,
            "platform_filter": platform_filter,
            "sort_by": sort_by,
            "date_from": request.GET.get("date_from", ""),
            "date_to": request.GET.get("date_to", ""),
        },
    )


def _build_provider_model_rows(request):
    cfg = get_budget_config()
    date_from = _parse_date(request.GET.get("date_from", ""))
    date_to = _parse_date(request.GET.get("date_to", ""))
    tz = _safe_tz(cfg.billing_timezone)
    if date_from:
        start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    else:
        start, _, _ = current_billing_period_bounds(tz_name=cfg.billing_timezone)
    if date_to:
        end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), tz)
    else:
        _, end, _ = current_billing_period_bounds(tz_name=cfg.billing_timezone)

    qs = APIUsageLog.objects.filter(logged_at__gte=start, logged_at__lt=end)
    grouped = (
        qs.values("platform", "model_identifier", "pricing_version")
        .annotate(
            requests=Count("id"),
            failed=Count("id", filter=~Q(status=ProviderExecution.STATUS_SUCCESS)),
            retries=Count("id", filter=Q(attempt_number__gt=1)),
            input_tokens=Sum("input_tokens"),
            output_tokens=Sum("output_tokens"),
            total_tokens=Sum("total_tokens"),
            search_actions=Sum("billable_search_actions"),
            search_calls=Sum("search_calls"),
            token_cost=Sum("token_cost_usd"),
            search_cost=Sum("search_cost_usd"),
            total_cost=Sum("total_cost_usd"),
            retry_cost=Sum("total_cost_usd", filter=Q(attempt_number__gt=1)),
        )
        .order_by("platform", "model_identifier", "pricing_version")
    )
    rows = []
    for g in grouped:
        tot = g["total_cost"] or Decimal("0")
        rows.append(
            {
                "platform": g["platform"],
                "model": g["model_identifier"] or "—",
                "pricing_version": g["pricing_version"] or "unpriced",
                "requests": g["requests"] or 0,
                "failed": g["failed"] or 0,
                "retries": g["retries"] or 0,
                "input_tokens": g["input_tokens"] or 0,
                "output_tokens": g["output_tokens"] or 0,
                "total_tokens": g["total_tokens"] or 0,
                "search_actions": g["search_actions"] if g["search_actions"] is not None else (g["search_calls"] or 0),
                "token_cost_usd": g["token_cost"] or Decimal("0"),
                "search_cost_usd": g["search_cost"] or Decimal("0"),
                "retry_cost_usd": g["retry_cost"] or Decimal("0"),
                "total_cost_usd": tot,
                "total_cost_inr": usd_to_inr(tot, cfg.usd_to_inr_rate),
            }
        )
    return rows, cfg


@admin_required
def ai_usage_providers(request):
    rows, cfg = _build_provider_model_rows(request)
    return render(
        request,
        "admin_portal/ai_usage_providers.html",
        {
            "active_tab": "providers",
            "cfg": cfg,
            "rows": rows,
            "date_from": request.GET.get("date_from", ""),
            "date_to": request.GET.get("date_to", ""),
        },
    )


@admin_required
def ai_usage_export_csv(request, export_kind: str):
    if export_kind == "customers":
        rows, cfg, _, _, _ = _build_customer_cost_rows(request)
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="geo-admin-ai-customer-costs.csv"'
        resp["X-Content-Type-Options"] = "nosniff"
        w = csv.writer(resp)
        w.writerow(["Customer", "Email", "Plan", "Businesses", "Runs", "OpenAI Reqs", "Gemini Reqs", "Tokens", "Search Actions", "OpenAI Est USD", "Gemini Est USD", "Total Est USD", "Est INR", "Exec Util %"])
        for r in rows:
            w.writerow([_safe_csv_cell(x) for x in [
                r["customer"].display_name, r["customer"].email, r["plan_name"], r["biz_count"], r["runs"],
                r["openai_requests"], r["gemini_requests"], r["total_tokens"], r["search_actions"],
                r["openai_cost_usd"], r["gemini_cost_usd"], r["total_cost_usd"], r["total_cost_inr"], r["util_pct"],
            ]])
        return resp
    if export_kind == "providers":
        rows, cfg = _build_provider_model_rows(request)
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="geo-admin-ai-provider-costs.csv"'
        resp["X-Content-Type-Options"] = "nosniff"
        w = csv.writer(resp)
        w.writerow(["Provider", "Model", "Pricing Version", "Requests", "Failed", "Retries", "Input Tokens", "Output Tokens", "Search Actions", "Token Cost USD", "Search Cost USD", "Retry Cost USD", "Total Est USD", "Est INR"])
        for r in rows:
            w.writerow([_safe_csv_cell(x) for x in [
                r["platform"], r["model"], r["pricing_version"], r["requests"], r["failed"], r["retries"],
                r["input_tokens"], r["output_tokens"], r["search_actions"],
                r["token_cost_usd"], r["search_cost_usd"], r["retry_cost_usd"], r["total_cost_usd"], r["total_cost_inr"],
            ]])
        return resp
    return HttpResponse("Unknown export type", status=400)


@admin_required
def ai_usage_budgets(request):
    cfg = get_budget_config()
    if request.method == "POST":
        prev = {
            "monthly_openai_budget_usd": str(cfg.monthly_openai_budget_usd) if cfg.monthly_openai_budget_usd is not None else None,
            "monthly_gemini_budget_usd": str(cfg.monthly_gemini_budget_usd) if cfg.monthly_gemini_budget_usd is not None else None,
            "monthly_combined_budget_usd": str(cfg.monthly_combined_budget_usd) if cfg.monthly_combined_budget_usd is not None else None,
            "openai_emergency_disabled": cfg.openai_emergency_disabled,
            "gemini_emergency_disabled": cfg.gemini_emergency_disabled,
            "hard_limit_enabled": cfg.hard_limit_enabled,
        }
        form = PlatformBudgetConfigForm(request.POST, instance=cfg)
        if form.is_valid():
            updated = form.save(commit=False)
            updated.updated_by = request.user
            updated.save()
            log_admin_action(
                actor=request.user,
                action="ai_budget.updated",
                target_type="PlatformBudgetConfig",
                target_id=updated.id,
                target_label="Platform AI Budget & Controls",
                previous_values=prev,
                new_values={
                    "monthly_openai_budget_usd": str(updated.monthly_openai_budget_usd) if updated.monthly_openai_budget_usd is not None else None,
                    "monthly_gemini_budget_usd": str(updated.monthly_gemini_budget_usd) if updated.monthly_gemini_budget_usd is not None else None,
                    "monthly_combined_budget_usd": str(updated.monthly_combined_budget_usd) if updated.monthly_combined_budget_usd is not None else None,
                    "openai_emergency_disabled": updated.openai_emergency_disabled,
                    "gemini_emergency_disabled": updated.gemini_emergency_disabled,
                    "hard_limit_enabled": updated.hard_limit_enabled,
                },
                ip_address=get_client_ip(request),
            )
            messages.success(request, "Platform AI budget & emergency controls updated.")
            return redirect("admin_portal:ai_usage_budgets")
    else:
        form = PlatformBudgetConfigForm(instance=cfg)

    alerts_page = Paginator(CostAlert.objects.select_related("customer", "business"), 20).get_page(request.GET.get("page"))

    # Historical monthly spending (last 6 months)
    tz = _safe_tz(cfg.billing_timezone)
    cur_date = timezone.localtime(timezone.now(), tz).date().replace(day=1)
    y, m = cur_date.year, cur_date.month
    monthly_history = []
    for _ in range(6):
        ms = timezone.make_aware(datetime(y, m, 1, 0, 0, 0), tz)
        me = timezone.make_aware(datetime(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1, 0, 0, 0), tz)
        oa = _monthly_usage_aggregates(platform="openai", start=ms, end=me)
        gm = _monthly_usage_aggregates(platform="gemini", start=ms, end=me)
        all_m = _monthly_usage_aggregates(start=ms, end=me)
        monthly_history.append({
            "period": f"{y:04d}-{m:02d}",
            "openai_usd": oa["total_cost_usd"],
            "gemini_usd": gm["total_cost_usd"],
            "total_usd": all_m["total_cost_usd"],
            "total_inr": usd_to_inr(all_m["total_cost_usd"], cfg.usd_to_inr_rate),
            "requests": all_m["requests"],
        })
        m -= 1
        if m == 0:
            m = 12
            y -= 1

    return render(
        request,
        "admin_portal/ai_usage_budgets.html",
        {
            "active_tab": "budgets",
            "cfg": cfg,
            "form": form,
            "page_obj": alerts_page,
            "monthly_history": monthly_history,
        },
    )


@admin_required
@require_POST
def ai_usage_alert_ack(request, alert_id: int):
    alert = get_object_or_404(CostAlert, pk=alert_id)
    alert.is_acknowledged = True
    alert.acknowledged_by = request.user
    alert.acknowledged_at = timezone.now()
    alert.save(update_fields=["is_acknowledged", "acknowledged_by", "acknowledged_at"])
    log_admin_action(
        actor=request.user,
        action="ai_alert.acknowledged",
        target_type="CostAlert",
        target_id=alert.id,
        target_label=alert.title,
        ip_address=get_client_ip(request),
    )
    messages.success(request, f"Alert acknowledged: {alert.title}")
    return redirect(request.POST.get("next") or "admin_portal:ai_usage_budgets")


@admin_required
def ai_usage_pricing(request):
    if request.method == "POST":
        form = ProviderPricingForm(request.POST)
        if form.is_valid():
            rule = form.save(commit=False)
            rule.created_by = request.user
            rule.is_placeholder = False
            rule.save()
            log_admin_action(
                actor=request.user,
                action="ai_pricing.created",
                target_type="ProviderPricing",
                target_id=rule.id,
                target_label=f"{rule.provider}/{rule.model} ({rule.version_label})",
                new_values={
                    "input": str(rule.input_price_per_million),
                    "output": str(rule.output_price_per_million),
                    "cached": str(rule.cached_input_price_per_million),
                    "reasoning": str(rule.reasoning_price_per_million),
                    "search": str(rule.search_price_per_unit),
                    "effective_from": str(rule.effective_from),
                },
                ip_address=get_client_ip(request),
            )
            messages.success(
                request,
                f"Created pricing version '{rule.version_label}' for {rule.provider}/{rule.model}. Past usage costs remain preserved.",
            )
            return redirect("admin_portal:ai_usage_pricing")
    else:
        form = ProviderPricingForm()

    rules = ProviderPricing.objects.select_related("created_by").all()
    return render(
        request,
        "admin_portal/ai_usage_pricing.html",
        {
            "active_tab": "pricing",
            "form": form,
            "rules": rules,
        },
    )


@admin_required
@require_POST
def ai_usage_pricing_toggle(request, rule_id: int):
    rule = get_object_or_404(ProviderPricing, pk=rule_id)
    prev = rule.is_active
    rule.is_active = not rule.is_active
    rule.save(update_fields=["is_active", "updated_at"])
    log_admin_action(
        actor=request.user,
        action="ai_pricing.toggled",
        target_type="ProviderPricing",
        target_id=rule.id,
        target_label=f"{rule.provider}/{rule.model} ({rule.version_label})",
        previous_values={"is_active": prev},
        new_values={"is_active": rule.is_active},
        ip_address=get_client_ip(request),
    )
    messages.success(request, f"Pricing rule '{rule.version_label}' {'activated' if rule.is_active else 'deactivated'}.")
    return redirect("admin_portal:ai_usage_pricing")


@admin_required
def ai_usage_adjust_log(request, log_id: int):
    usage_log = get_object_or_404(APIUsageLog.objects.select_related("business", "customer", "monitoring_run"), pk=log_id)
    if request.method == "POST":
        form = UsageLogAdjustmentForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            adjust_usage_log(
                usage_log,
                actor=request.user,
                adjustment_reason=d["adjustment_reason"],
                token_cost_usd=d["token_cost_usd"],
                search_cost_usd=d["search_cost_usd"],
                other_cost_usd=d["other_cost_usd"],
                ip_address=get_client_ip(request),
            )
            messages.success(request, f"Audited adjustment applied to Usage Log #{usage_log.id}.")
            if usage_log.monitoring_run_id:
                return redirect("admin_portal:monitoring_run_detail", run_id=usage_log.monitoring_run_id)
            return redirect("admin_portal:ai_usage")
    else:
        form = UsageLogAdjustmentForm(
            initial={
                "token_cost_usd": usage_log.token_cost_usd or Decimal("0.00000000"),
                "search_cost_usd": usage_log.search_cost_usd or Decimal("0.00000000"),
                "other_cost_usd": usage_log.other_cost_usd or Decimal("0.00000000"),
            }
        )
    return render(
        request,
        "admin_portal/ai_usage_adjust.html",
        {"usage_log": usage_log, "form": form},
    )


@admin_required
def ai_provider_management(request):
    """Admin-only AI Provider Activation & Readiness dashboard (never exposes API keys)."""
    provider_statuses = get_all_provider_statuses()
    audit_events = list(
        AdminAuditLog.objects.filter(action__startswith="ai_provider.")
        .select_related("actor")
        .order_by("-created_at", "-id")[:20]
    )
    return render(
        request,
        "admin_portal/ai_provider_management.html",
        {
            "active_tab": "provider_management",
            "provider_statuses": provider_statuses,
            "audit_events": audit_events,
            "ai_provider_mode": provider_statuses[0]["ai_provider_mode"] if provider_statuses else "mock",
        },
    )


@admin_required
@require_POST
def ai_provider_toggle(request, provider: str):
    """Enable or disable Google Gemini / OpenAI immediately with AdminAuditLog trail."""
    p = (provider or "").strip().lower()
    if p not in SUPPORTED_PROVIDERS:
        messages.error(request, f"Unsupported AI provider: {provider}.")
        return redirect("admin_portal:ai_provider_management")

    action_val = (request.POST.get("enabled") or "").strip().lower()
    target_enabled = action_val in {"1", "true", "yes", "enable"}
    notes = (request.POST.get("notes") or "").strip()

    _, st = set_provider_enabled(
        p,
        target_enabled,
        actor=request.user,
        notes=notes,
        ip_address=get_client_ip(request),
    )

    if target_enabled:
        if st["effective_available"]:
            messages.success(request, f"{st['label']} is now ENABLED and available to eligible customers immediately.")
        else:
            missing = " ".join(st["blocking_reasons"]) or "Check missing prerequisites below."
            messages.warning(
                request,
                f"{st['label']} was enabled by Admin, but it is NOT yet available to customers: {missing}",
            )
    else:
        messages.success(
            request,
            f"{st['label']} is now DISABLED immediately. Queued tasks for {st['label']} will be skipped before calling the API and unused credits will be released.",
        )
    return redirect("admin_portal:ai_provider_management")
