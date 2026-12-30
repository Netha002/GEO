"""Database-driven GEO Intelligence SaaS Dashboard, Question Drilldown, Competitor & Citation Analytics."""
from collections import Counter, defaultdict
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.permissions import customer_required
from apps.accounts.plans import get_plan_limits

from apps.businesses.mixins import get_tenant_business, resolve_selected_business
from apps.monitoring.models import (
    BrandMention,
    Citation,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
    WeeklyMetric,
)
from apps.monitoring.services.monitoring_orchestrator import (
    build_execution_records,
    compute_historical_deltas,
)
from apps.monitoring.services.visibility_engine import CITATION_DEFINITION, calculate_visibility
from apps.reports.services.report_builder import _derive_factual_opportunities


@customer_required
def overview(request):
    """Main GEO SaaS dashboard displaying database-queried visibility KPIs, platform comparison, question matrix & Chart.js trends."""
    business = resolve_selected_business(request)
    if not business:
        return render(request, "dashboard/overview.html", {"business": None})

    limits = get_plan_limits(request.user, business=business)
    latest_run = business.monitoring_runs.select_related("prompt_set_version").order_by("-started_at").first()
    if limits.historical_data_access:
        runs = list(business.monitoring_runs.select_related("prompt_set_version").order_by("-started_at")[:20])
        selected_run_id = request.GET.get("run")
        if selected_run_id and selected_run_id.isdigit():
            active_run = business.monitoring_runs.filter(pk=int(selected_run_id)).first() or (runs[0] if runs else None)
        else:
            active_run = runs[0] if runs else None
    else:
        # Block direct URL bypass to older historical runs while preserving access to the latest run
        selected_run_id = request.GET.get("run")
        if selected_run_id and selected_run_id.isdigit() and latest_run and int(selected_run_id) != latest_run.id:
            return render(
                request,
                "components/forbidden.html",
                {
                    "error_message": (
                        f"Historical run access is not enabled on your {limits.plan_name} plan. "
                        "Only the latest monitoring run is available."
                    )
                },
                status=403,
            )
        runs = [latest_run] if latest_run else []
        active_run = latest_run

    schedule = MonitoringSchedule.objects.filter(business=business).first()

    overall_metric = None
    openai_metric = None
    gemini_metric = None
    question_matrix = []
    competitor_summary = []
    citation_breakdown = {"customer": 0, "competitor": 0, "external": 0}
    gap_questions = []
    recommended_actions = []

    if active_run:
        run_metrics = {m.platform: m for m in active_run.weekly_metrics.all()}
        overall_metric = run_metrics.get(WeeklyMetric.PLATFORM_OVERALL)
        openai_metric = run_metrics.get(WeeklyMetric.PLATFORM_OPENAI)
        gemini_metric = run_metrics.get(WeeklyMetric.PLATFORM_GEMINI)

        # Build question-wise matrix (OpenAI mention/citation vs Gemini mention/citation)
        execs = (
            active_run.executions.select_related("prompt", "ai_response")
            .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
            .order_by("id")
        )
        grouped = {}
        for ex in execs:
            key = ex.prompt_id or ex.prompt_text_snapshot
            row = grouped.setdefault(
                key,
                {
                    "prompt_id": ex.prompt_id,
                    "question": ex.prompt_text_snapshot,
                    "category": ex.prompt_category_snapshot,
                    "openai": None,
                    "gemini": None,
                },
            )
            ai_resp = getattr(ex, "ai_response", None)
            biz_mention = None
            cust_cited = False
            comp_count = 0
            if ai_resp and ex.status == ProviderExecution.STATUS_SUCCESS:
                for m in ai_resp.brand_mentions.all():
                    if m.entity_type == BrandMention.ENTITY_BUSINESS:
                        biz_mention = m
                    elif m.entity_type == BrandMention.ENTITY_COMPETITOR:
                        comp_count += 1
                cust_cited = any(
                    c.classification == Citation.CLASS_CUSTOMER and c.is_explicit_citation is True
                    for c in ai_resp.citations.all()
                )

            row[ex.platform] = {
                "execution_id": ex.id,
                "status": ex.status,
                "search_executed": ex.search_executed,
                "mentioned": biz_mention is not None,
                "recommended": bool(biz_mention and biz_mention.is_recommended),
                "sentiment": biz_mention.sentiment if biz_mention else "",
                "position": biz_mention.position if biz_mention else None,
                "position_type": biz_mention.position_type if biz_mention else "none",
                "appearance_order": biz_mention.appearance_order if biz_mention else None,
                "cited": cust_cited,
                "competitors_count": comp_count,
            }
        question_matrix = list(grouped.values())

        # Compute live run visibility details (citation breakdown, competitor gaps)
        records = build_execution_records(active_run)
        tracked_comps = list(business.competitors.filter(is_active=True).values_list("name", flat=True))
        vis_report = calculate_visibility(records, tracked_competitors=tracked_comps)
        citation_breakdown = vis_report.citation_breakdown
        gap_questions = vis_report.competitor_gap_questions
        missing_for_recs = [
            {"question": g["prompt_text"], "competitors_seen": g["competitors"]}
            for g in gap_questions
        ]
        recommended_actions = _derive_factual_opportunities(
            business=business,
            visibility=vis_report,
            missing_questions=missing_for_recs,
            oa_bucket=vis_report.by_platform.get("openai"),
            gm_bucket=vis_report.by_platform.get("gemini"),
        )

        for comp_name, c_stats in vis_report.overall.competitor_metrics.items():
            competitor_summary.append(
                {
                    "name": comp_name,
                    "mention_rate": c_stats["mention_rate"]["rate"],
                    "mention_num": c_stats["mention_rate"]["numerator"],
                    "mention_den": c_stats["mention_rate"]["denominator"],
                    "recommendation_rate": c_stats["recommendation_rate"]["rate"],
                    "share_of_voice": c_stats["share_of_voice"]["rate"],
                }
            )
        competitor_summary.sort(key=lambda x: (x["mention_rate"] or 0), reverse=True)

    if limits.historical_data_access:
        deltas = compute_historical_deltas(
            business,
            platform=WeeklyMetric.PLATFORM_OVERALL,
            reference_metric=overall_metric,
        )
        history_overall = list(
            reversed(
                list(
                    WeeklyMetric.objects.filter(business=business, platform=WeeklyMetric.PLATFORM_OVERALL)
                    .order_by("-week_start", "-calculated_at")[:16]
                )
            )
        )
    else:
        deltas = {
            "latest": overall_metric,
            "previous_week": None,
            "previous_month": None,
            "wow_deltas": {},
            "mom_deltas": {},
            "previous_week_label": "",
            "previous_month_label": "",
            "mom_comparison_basis": "",
        }
        history_overall = []
    run_ids = [m.monitoring_run_id for m in history_overall if m.monitoring_run_id]
    history_openai = {
        m.monitoring_run_id: m
        for m in WeeklyMetric.objects.filter(
            business=business,
            platform=WeeklyMetric.PLATFORM_OPENAI,
            monitoring_run_id__in=run_ids,
        )
    }
    history_gemini = {
        m.monitoring_run_id: m
        for m in WeeklyMetric.objects.filter(
            business=business,
            platform=WeeklyMetric.PLATFORM_GEMINI,
            monitoring_run_id__in=run_ids,
        )
    }

    distinct_weeks = len({m.week_start for m in history_overall})
    chart_labels = [
        (
            f"{m.week_start.strftime('%d %b')} (#{m.monitoring_run_id})"
            if distinct_weeks < len(history_overall) and m.monitoring_run_id
            else m.week_start.strftime("%d %b %Y")
        )
        for m in history_overall
    ]
    chart_payload = {
        "labels": chart_labels,
        "mention_rate": [m.brand_mention_rate for m in history_overall],
        "citation_rate": [m.website_citation_rate for m in history_overall],
        "recommendation_rate": [m.recommendation_rate for m in history_overall],
        "share_of_voice": [m.share_of_voice_rate for m in history_overall],
        "openai_mention": [
            history_openai[m.monitoring_run_id].brand_mention_rate
            if m.monitoring_run_id in history_openai else None
            for m in history_overall
        ],
        "gemini_mention": [
            history_gemini[m.monitoring_run_id].brand_mention_rate
            if m.monitoring_run_id in history_gemini else None
            for m in history_overall
        ],
        "citation_breakdown": citation_breakdown,
    }

    from apps.monitoring.services.provider_availability import is_provider_admin_enabled
    from apps.google_integrations.services.gbp_sync_service import get_gbp_dashboard_summary
    from apps.google_integrations.services.gsc_sync_service import get_gsc_dashboard_summary
    from apps.google_integrations.services.oauth_service import get_integration_config
    from apps.growth.models import GrowthTarget, GrowthTask
    from django.db.models import Case, IntegerField, When

    openai_enabled = is_provider_admin_enabled("openai")
    gemini_enabled = is_provider_admin_enabled("gemini")
    show_openai = openai_enabled or (openai_metric is not None) or any(v is not None for v in chart_payload["openai_mention"])
    show_gemini = gemini_enabled or (gemini_metric is not None) or any(v is not None for v in chart_payload["gemini_mention"])

    gsc_summary = get_gsc_dashboard_summary(business)
    gbp_summary = get_gbp_dashboard_summary(business)
    google_cfg = get_integration_config()
    gbp_ready = google_cfg.is_gbp_ready()
    show_gbp_card = bool(gbp_ready or gbp_summary.get("connected"))
    growth_counts = {
        "open_targets": GrowthTarget.objects.filter(
            business=business, status__in=[GrowthTarget.STATUS_SUGGESTED, GrowthTarget.STATUS_ACCEPTED, GrowthTarget.STATUS_IN_PROGRESS]
        ).count(),
        "active_tasks": GrowthTask.objects.filter(
            business=business, status__in=[GrowthTask.STATUS_ACCEPTED, GrowthTask.STATUS_PLANNED, GrowthTask.STATUS_IN_PROGRESS]
        ).count(),
        "completed_tasks": GrowthTask.objects.filter(business=business, status=GrowthTask.STATUS_COMPLETED).count(),
    }
    top_tasks = list(
        GrowthTask.objects.filter(
            business=business,
            status__in=[GrowthTask.STATUS_SUGGESTED, GrowthTask.STATUS_ACCEPTED, GrowthTask.STATUS_PLANNED, GrowthTask.STATUS_IN_PROGRESS],
        )
        .annotate(
            priority_rank=Case(
                When(priority="high", then=0),
                When(priority="medium", then=1),
                default=2,
                output_field=IntegerField(),
            )
        )
        .order_by("priority_rank", "-created_at")[:3]
    )
    run_modal_ctx = _build_run_modal_context(request, business)

    return render(
        request,
        "dashboard/overview.html",
        {
            "business": business,
            "runs": runs,
            "active_run": active_run,
            "schedule": schedule,
            "overall_metric": overall_metric,
            "openai_metric": openai_metric,
            "gemini_metric": gemini_metric,
            "show_openai": show_openai,
            "show_gemini": show_gemini,
            "deltas": deltas,
            "question_matrix": question_matrix,
            "competitor_summary": competitor_summary,
            "citation_breakdown": citation_breakdown,
            "gap_questions": gap_questions[:5],
            "recommended_actions": recommended_actions,
            "top_tasks": top_tasks,
            "top_opportunities": recommended_actions[:3],
            "chart_payload": chart_payload,
            "gsc_summary": gsc_summary,
            "gbp_summary": gbp_summary,
            "gsc_ready": google_cfg.is_gsc_ready(),
            "gbp_ready": gbp_ready,
            "show_gbp_card": show_gbp_card,
            "growth_counts": growth_counts,
            **run_modal_ctx,
        },
    )


def _build_run_modal_context(request, business) -> dict:
    """Build authoritative credit estimate and form payload for the Run Visibility Check modal."""
    from apps.monitoring.forms import StartMonitoringForm
    from apps.monitoring.services.provider_availability import get_selectable_providers
    from apps.subscriptions.credit_services import estimate_run_credits

    selectable_providers = get_selectable_providers(request.user, business=business)
    planned_q_count = business.geo_prompts.filter(is_active=True).count()
    credit_estimate = estimate_run_credits(business, selectable_providers, planned_q_count, ensure_grant=False)
    credit_js_payload = {
        "question_count": planned_q_count,
        "available": float(credit_estimate["available"]),
        "reserved": float(credit_estimate["reserved"]),
        "has_active_subscription": bool(credit_estimate["has_active_subscription"]),
        "available_providers": selectable_providers,
        "providers": {
            row["provider"]: {
                "model": row["model"],
                "rate": float(row["rate_per_answer"]) if row["rate_per_answer"] is not None else None,
                "configured": bool(row["configured"]),
                "error": next(
                    (m["error"] for m in credit_estimate["missing_rates"] if m["provider"] == row["provider"]),
                    "",
                ),
            }
            for row in credit_estimate["per_provider"]
        },
    }
    return {
        "selectable_providers": selectable_providers,
        "planned_q_count": planned_q_count,
        "credit_estimate": credit_estimate,
        "credit_js_payload": credit_js_payload,
        "start_form": StartMonitoringForm(
            available_platforms=selectable_providers,
            initial={"platforms": selectable_providers},
        ),
    }


@customer_required
def visibility_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("dashboard:visibility", business_id=business.id)
    return redirect("businesses:list")


@customer_required
def visibility_workspace(request, business_id: int):
    """Canonical 4-tab AI Visibility workspace consolidating Questions, Competitors, Sources, and Schedule & History."""
    from apps.monitoring.forms import MonitoringScheduleForm
    from apps.monitoring.services.provider_availability import get_selectable_providers, is_provider_admin_enabled
    from apps.prompts.forms import GenerateQuestionsForm, GeoPromptForm
    from apps.prompts.models import GeoPrompt

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    limits = get_plan_limits(request.user, business=business)

    active_tab = (request.GET.get("tab") or "questions").strip().lower()
    if active_tab not in ("questions", "competitors", "sources", "schedule"):
        active_tab = "questions"

    latest_run = business.monitoring_runs.select_related("prompt_set_version").order_by("-started_at").first()
    active_count = business.geo_prompts.filter(is_active=True).count()
    run_modal_ctx = _build_run_modal_context(request, business)

    ctx = {
        "business": business,
        "active_tab": active_tab,
        "latest_run": latest_run,
        "active_count": active_count,
        **run_modal_ctx,
    }

    if active_tab == "questions":
        q = (request.GET.get("q") or "").strip()
        cat = (request.GET.get("category") or "").strip()
        status_filter = (request.GET.get("status") or "").strip()
        qs = business.geo_prompts.all().order_by("display_order", "id")
        if q:
            qs = qs.filter(question_text__icontains=q)
        if cat:
            qs = qs.filter(category=cat)
        if status_filter == "active":
            qs = qs.filter(is_active=True)
        elif status_filter == "inactive":
            qs = qs.filter(is_active=False)
        page_obj = Paginator(qs, 25).get_page(request.GET.get("page"))

        latest_results = {}
        if latest_run:
            execs = (
                latest_run.executions.select_related("ai_response")
                .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
            )
            for ex in execs:
                if not ex.prompt_id or ex.status != ProviderExecution.STATUS_SUCCESS:
                    continue
                ai_resp = getattr(ex, "ai_response", None)
                if not ai_resp:
                    continue
                entry = latest_results.setdefault(ex.prompt_id, {"mentioned": False, "recommended": False, "cited": False})
                for m in ai_resp.brand_mentions.all():
                    if m.entity_type == BrandMention.ENTITY_BUSINESS:
                        entry["mentioned"] = True
                        if m.is_recommended:
                            entry["recommended"] = True
                if any(c.classification == Citation.CLASS_CUSTOMER and c.is_explicit_citation is True for c in ai_resp.citations.all()):
                    entry["cited"] = True
        for p in page_obj.object_list:
            p.latest_result = latest_results.get(p.id)

        ctx.update({
            "page_obj": page_obj,
            "query": q,
            "selected_category": cat,
            "selected_status": status_filter,
            "categories": GeoPrompt.CATEGORY_CHOICES,
            "create_form": GeoPromptForm(business=business),
            "generate_form": GenerateQuestionsForm(),
        })

    elif active_tab == "competitors":
        competitors_list = list(business.competitors.all().order_by("name", "id"))
        competitor_rows = []
        gap_questions = []
        run_param = request.GET.get("run")
        if run_param and run_param.isdigit():
            requested_run = business.monitoring_runs.filter(pk=int(run_param)).first()
            if not limits.historical_data_access and requested_run and latest_run and requested_run.id != latest_run.id:
                return render(
                    request,
                    "components/forbidden.html",
                    {"error_message": f"Historical competitor runs are not enabled on your {limits.plan_name} plan."},
                    status=403,
                )
            active_run = requested_run or latest_run
        else:
            active_run = latest_run
        show_openai = is_provider_admin_enabled("openai")
        show_gemini = is_provider_admin_enabled("gemini")
        if limits.competitor_analytics_enabled and active_run:
            records = build_execution_records(active_run)
            tracked = [c.name for c in competitors_list if c.is_active]
            vis = calculate_visibility(records, tracked_competitors=tracked)
            gap_questions = vis.competitor_gap_questions
            oa_m = vis.by_platform.get("openai")
            gm_m = vis.by_platform.get("gemini")
            show_openai = show_openai or (oa_m is not None and oa_m.valid_responses > 0)
            show_gemini = show_gemini or (gm_m is not None and gm_m.valid_responses > 0)
            competitor_rows.append({
                "name": business.name,
                "is_customer": True,
                "mention_rate": vis.overall.brand_mention_rate.rate,
                "mention_num": vis.overall.brand_mention_rate.numerator,
                "mention_den": vis.overall.brand_mention_rate.denominator,
                "recommendation_rate": vis.overall.recommendation_rate.rate,
                "share_of_voice": vis.overall.competitor_share_of_voice.rate,
                "openai_mention": oa_m.brand_mention_rate.rate if oa_m else None,
                "gemini_mention": gm_m.brand_mention_rate.rate if gm_m else None,
            })
            for comp_name, stats in vis.overall.competitor_metrics.items():
                competitor_rows.append({
                    "name": comp_name,
                    "is_customer": False,
                    "mention_rate": stats["mention_rate"]["rate"],
                    "mention_num": stats["mention_rate"]["numerator"],
                    "mention_den": stats["mention_rate"]["denominator"],
                    "recommendation_rate": stats["recommendation_rate"]["rate"],
                    "share_of_voice": stats["share_of_voice"]["rate"],
                    "openai_mention": oa_m.competitor_metrics.get(comp_name, {}).get("mention_rate", {}).get("rate") if oa_m else None,
                    "gemini_mention": gm_m.competitor_metrics.get(comp_name, {}).get("mention_rate", {}).get("rate") if gm_m else None,
                })
            competitor_rows.sort(key=lambda x: (x["mention_rate"] or 0), reverse=True)

        ctx.update({
            "competitor_analytics_enabled": limits.competitor_analytics_enabled,
            "competitors_list": competitors_list,
            "competitor_rows": competitor_rows,
            "gap_questions": gap_questions,
            "active_run": active_run,
            "show_openai": show_openai,
            "show_gemini": show_gemini,
        })

    elif active_tab == "sources":
        class_filter = (request.GET.get("classification") or "").strip()
        tier_filter = (request.GET.get("tier") or "explicit").strip()
        q = (request.GET.get("q") or "").strip()
        qs = Citation.objects.filter(monitoring_run__business=business).select_related("monitoring_run", "prompt", "competitor")
        if tier_filter == "explicit":
            qs = qs.filter(is_explicit_citation=True)
        elif tier_filter == "retrieved":
            qs = qs.filter(is_explicit_citation=False)
        if class_filter:
            qs = qs.filter(classification=class_filter)
        if q:
            qs = qs.filter(Q(normalized_domain__icontains=q) | Q(original_url__icontains=q) | Q(page_title__icontains=q))
        if not limits.historical_data_access:
            qs = qs.filter(monitoring_run=latest_run) if latest_run else qs.none()
            base_filter = Q(monitoring_run=latest_run) if latest_run else Q(pk__isnull=True)
        else:
            base_filter = Q()

        explicit_qs = Citation.objects.filter(
            monitoring_run__business=business,
            is_explicit_citation=True,
            is_duplicate_in_response=False,
        ).filter(base_filter)
        retrieved_only_count = Citation.objects.filter(
            monitoring_run__business=business,
            is_explicit_citation=False,
            is_duplicate_in_response=False,
        ).filter(base_filter).count()
        totals = {
            "customer": explicit_qs.filter(classification=Citation.CLASS_CUSTOMER).count(),
            "competitor": explicit_qs.filter(classification=Citation.CLASS_COMPETITOR).count(),
            "external": explicit_qs.filter(classification=Citation.CLASS_EXTERNAL).count(),
            "retrieved_only": retrieved_only_count,
        }
        top_urls = list(
            explicit_qs.values("original_url", "normalized_domain", "page_title", "classification")
            .annotate(
                total_citations=Count("id"),
                openai_count=Count("id", filter=Q(platform="openai")),
                gemini_count=Count("id", filter=Q(platform="gemini")),
            )
            .order_by("-total_citations")[:20]
        )
        show_openai = is_provider_admin_enabled("openai") or Citation.objects.filter(monitoring_run__business=business, platform="openai").exists()
        show_gemini = is_provider_admin_enabled("gemini") or Citation.objects.filter(monitoring_run__business=business, platform="gemini").exists()
        ctx.update({
            "totals": totals,
            "top_urls": top_urls,
            "page_obj": Paginator(qs.order_by("-cited_at"), 25).get_page(request.GET.get("page")),
            "class_filter": class_filter,
            "tier_filter": tier_filter,
            "query": q,
            "show_openai": show_openai,
            "show_gemini": show_gemini,
        })

    elif active_tab == "schedule":
        schedule = MonitoringSchedule.objects.filter(business=business).first()
        selectable_providers = get_selectable_providers(request.user, business=business)
        profile = getattr(request.user, "profile", None)
        tz_label = (schedule.schedule_timezone if schedule and schedule.schedule_timezone else (profile.timezone_name if profile else "Asia/Kolkata"))
        if schedule is not None:
            init_platforms = [p for p in (schedule.enabled_platforms or []) if p in selectable_providers] or selectable_providers
            schedule_form = MonitoringScheduleForm(
                instance=schedule,
                available_platforms=selectable_providers,
                min_frequency_days=limits.min_frequency_days,
                initial={"enabled_platforms": init_platforms},
            )
        else:
            schedule_form = MonitoringScheduleForm(
                available_platforms=selectable_providers,
                min_frequency_days=limits.min_frequency_days,
                initial={
                    "enabled_platforms": selectable_providers,
                    "frequency_days": max(7, limits.min_frequency_days),
                    "preferred_local_hour": 6,
                },
            )
        if limits.historical_data_access:
            history_runs = list(business.monitoring_runs.prefetch_related("weekly_metrics").order_by("-started_at")[:25])
        else:
            history_runs = list(business.monitoring_runs.prefetch_related("weekly_metrics").order_by("-started_at")[:1])
        for r in history_runs:
            r.overall_metric = next((m for m in r.weekly_metrics.all() if m.platform == "overall"), None)
        ctx.update({
            "schedule": schedule,
            "schedule_form": schedule_form,
            "schedule_tz_label": tz_label,
            "history_runs": history_runs,
            "historical_access_enabled": limits.historical_data_access,
        })

    return render(request, "dashboard/visibility.html", ctx)


@customer_required
def question_answer_detail(request, business_id: int, run_id: int, prompt_id: int):
    """Inspect complete AI answers, citations, Google Search suggestions, and brand detection evidence for a single question."""
    business = get_tenant_business(request.user, business_id)
    run = get_object_or_404(MonitoringRun, pk=run_id, business=business)
    limits = get_plan_limits(request.user, business=business)
    if not limits.historical_data_access:
        latest_run = business.monitoring_runs.order_by("-started_at").first()
        if latest_run and run.id != latest_run.id:
            return render(
                request,
                "components/forbidden.html",
                {"error_message": f"Historical answer inspection is not enabled on your {limits.plan_name} plan."},
                status=403,
            )
    executions = list(
        run.executions.filter(prompt_id=prompt_id)
        .select_related("prompt", "ai_response")
        .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
        .order_by("platform")
    )
    if not executions:
        # Allow fallback lookup by execution_id if prompt was deleted
        executions = list(
            run.executions.filter(pk=prompt_id)
            .select_related("prompt", "ai_response")
            .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
        )
    question_text = executions[0].prompt_text_snapshot if executions else "Benchmark Question"
    for ex in executions:
        ai_resp = getattr(ex, "ai_response", None)
        if ai_resp:
            all_cits = list(ai_resp.citations.all())
            ex.explicit_citations = [c for c in all_cits if c.is_explicit_citation is True]
            ex.retrieved_only_sources = [c for c in all_cits if c.is_explicit_citation is False]
            ex.legacy_unknown_citations = [c for c in all_cits if c.is_explicit_citation is None]
        else:
            ex.explicit_citations = []
            ex.retrieved_only_sources = []
            ex.legacy_unknown_citations = []
    return render(
        request,
        "dashboard/question_detail.html",
        {
            "business": business,
            "run": run,
            "question_text": question_text,
            "executions": executions,
        },
    )


@customer_required
def competitor_analytics(request, business_id: int):
    """Redirect legacy Competitor Analytics GET route to consolidated AI Visibility Competitors tab (404/403 first)."""
    from urllib.parse import urlencode
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    limits = get_plan_limits(request.user, business=business)
    if not limits.competitor_analytics_enabled:
        messages.error(request, f"Competitor analytics are not enabled on your {limits.plan_name} plan.")
        return redirect("dashboard:overview")
    request.session["selected_business_id"] = business.id

    latest_run = business.monitoring_runs.order_by("-started_at").first()
    run_param = request.GET.get("run")
    if not limits.historical_data_access and run_param and run_param.isdigit() and latest_run and int(run_param) != latest_run.id:
        return render(
            request,
            "components/forbidden.html",
            {"error_message": f"Historical competitor runs are not enabled on your {limits.plan_name} plan."},
            status=403,
        )
    params = {"tab": "competitors"}
    if run_param:
        params["run"] = run_param
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?{urlencode(params)}")


@customer_required
def citation_analytics(request, business_id: int):
    """Redirect legacy Citation Analysis GET route to consolidated AI Visibility Cited Sources tab (404 first)."""
    from urllib.parse import urlencode
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    params = {"tab": "sources"}
    for key in ("q", "tier", "classification", "platform", "page"):
        val = (request.GET.get(key) or "").strip()
        if val:
            params[key] = val
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?{urlencode(params)}")


_SWITCH_TARGET_URL_NAMES = {
    "overview": ("dashboard:overview", ""),
    "visibility": ("dashboard:visibility", ""),
    "visibility_questions": ("dashboard:visibility", "questions"),
    "visibility_competitors": ("dashboard:visibility", "competitors"),
    "visibility_sources": ("dashboard:visibility", "sources"),
    "visibility_schedule": ("dashboard:visibility", "schedule"),
    "prompts": ("dashboard:visibility", "questions"),
    "competitors": ("dashboard:visibility", "competitors"),
    "competitor_create": ("businesses:competitor_create", ""),
    "business_detail": ("businesses:detail", ""),
    "monitoring_execution": ("dashboard:visibility", "schedule"),
    "monitoring_history": ("dashboard:visibility", "schedule"),
    "competitor_analytics": ("dashboard:visibility", "competitors"),
    "citations": ("dashboard:visibility", "sources"),
    "reports": ("reports:list", ""),
    "growth": ("growth:plan", ""),
    "growth_plan": ("growth:plan", ""),
    "growth_assistant": ("growth:assistant", ""),
    "growth_targets": ("growth:plan", ""),
    "growth_roadmap": ("growth:plan", ""),
    "growth_tasks": ("growth:plan", ""),
    "growth_progress": ("growth:progress", ""),
    "google_connections": ("google_integrations:connections", ""),
    "gsc_dashboard": ("google_integrations:gsc_dashboard", ""),
    "gbp_dashboard": ("google_integrations:gbp_dashboard", ""),
}


@customer_required
def switch_business(request, business_id: int):
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    target_key = (request.GET.get("target") or "overview").strip().lower()
    url_name, tab = _SWITCH_TARGET_URL_NAMES.get(target_key, ("dashboard:overview", ""))
    if url_name == "dashboard:overview":
        return redirect("dashboard:overview")
    dest = reverse(url_name, kwargs={"business_id": business.id})
    if tab:
        dest = f"{dest}?tab={tab}"
    return redirect(dest)
