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

    chart_payload = {
        "labels": [m.week_start.strftime("%d %b %Y") for m in history_overall],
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
            "deltas": deltas,
            "question_matrix": question_matrix,
            "competitor_summary": competitor_summary,
            "citation_breakdown": citation_breakdown,
            "gap_questions": gap_questions[:5],
            "chart_payload": chart_payload,
        },
    )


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
    """Dedicated competitor analytics: mention rates, recommendation rates, top competitors, and competitor gap questions."""
    business = get_tenant_business(request.user, business_id)
    limits = get_plan_limits(request.user, business=business)
    if not limits.competitor_analytics_enabled:
        messages.error(request, f"Competitor analytics are not enabled on your {limits.plan_name} plan.")
        return redirect("dashboard:overview")
    request.session["selected_business_id"] = business.id

    latest_run = business.monitoring_runs.order_by("-started_at").first()
    run_param = request.GET.get("run")
    if limits.historical_data_access:
        runs = list(business.monitoring_runs.order_by("-started_at")[:20])
        active_run = (
            business.monitoring_runs.filter(pk=int(run_param)).first()
            if (run_param and run_param.isdigit())
            else (runs[0] if runs else None)
        )
    else:
        if run_param and run_param.isdigit() and latest_run and int(run_param) != latest_run.id:
            return render(
                request,
                "components/forbidden.html",
                {"error_message": f"Historical competitor runs are not enabled on your {limits.plan_name} plan."},
                status=403,
            )
        runs = [latest_run] if latest_run else []
        active_run = latest_run

    competitor_rows = []
    gap_questions = []
    chart_data = {"labels": [], "mention_rates": [], "recommendation_rates": []}

    if active_run:
        records = build_execution_records(active_run)
        tracked = list(business.competitors.filter(is_active=True).values_list("name", flat=True))
        vis = calculate_visibility(records, tracked_competitors=tracked)
        gap_questions = vis.competitor_gap_questions

        # Include customer business first for direct comparison
        competitor_rows.append(
            {
                "name": business.name,
                "is_customer": True,
                "mention_rate": vis.overall.brand_mention_rate.rate,
                "mention_num": vis.overall.brand_mention_rate.numerator,
                "mention_den": vis.overall.brand_mention_rate.denominator,
                "recommendation_rate": vis.overall.recommendation_rate.rate,
                "share_of_voice": vis.overall.competitor_share_of_voice.rate,
                "openai_mention": vis.by_platform["openai"].brand_mention_rate.rate if "openai" in vis.by_platform else None,
                "gemini_mention": vis.by_platform["gemini"].brand_mention_rate.rate if "gemini" in vis.by_platform else None,
            }
        )

        for comp_name, stats in vis.overall.competitor_metrics.items():
            oa_m = vis.by_platform.get("openai")
            gm_m = vis.by_platform.get("gemini")
            competitor_rows.append(
                {
                    "name": comp_name,
                    "is_customer": False,
                    "mention_rate": stats["mention_rate"]["rate"],
                    "mention_num": stats["mention_rate"]["numerator"],
                    "mention_den": stats["mention_rate"]["denominator"],
                    "recommendation_rate": stats["recommendation_rate"]["rate"],
                    "share_of_voice": stats["share_of_voice"]["rate"],
                    "openai_mention": oa_m.competitor_metrics.get(comp_name, {}).get("mention_rate", {}).get("rate") if oa_m else None,
                    "gemini_mention": gm_m.competitor_metrics.get(comp_name, {}).get("mention_rate", {}).get("rate") if gm_m else None,
                }
            )

        competitor_rows.sort(key=lambda x: (x["mention_rate"] or 0), reverse=True)
        chart_data = {
            "labels": [r["name"] for r in competitor_rows],
            "mention_rates": [r["mention_rate"] or 0 for r in competitor_rows],
            "recommendation_rates": [r["recommendation_rate"] or 0 for r in competitor_rows],
        }

    return render(
        request,
        "dashboard/competitors.html",
        {
            "business": business,
            "runs": runs,
            "active_run": active_run,
            "competitor_rows": competitor_rows,
            "gap_questions": gap_questions,
            "chart_data": chart_data,
        },
    )


@customer_required
def citation_analytics(request, business_id: int):
    """Dedicated citation analysis: explicit answer citations separated from retrieved-only search sources."""
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    platform_filter = (request.GET.get("platform") or "").strip()
    class_filter = (request.GET.get("classification") or "").strip()
    tier_filter = (request.GET.get("tier") or "explicit").strip()
    q = (request.GET.get("q") or "").strip()

    qs = Citation.objects.filter(monitoring_run__business=business).select_related("monitoring_run", "prompt", "competitor")
    if tier_filter == "explicit":
        qs = qs.filter(is_explicit_citation=True)
    elif tier_filter == "retrieved":
        qs = qs.filter(is_explicit_citation=False)
    elif tier_filter == "legacy":
        qs = qs.filter(is_explicit_citation__isnull=True)
    if platform_filter:
        qs = qs.filter(platform=platform_filter)
    if class_filter:
        qs = qs.filter(classification=class_filter)
    if q:
        qs = qs.filter(
            Q(normalized_domain__icontains=q) | Q(original_url__icontains=q) | Q(page_title__icontains=q)
        )

    # Enforce historical_data_access for citation history & multi-run trend chart
    limits = get_plan_limits(request.user, business=business)
    latest_run = business.monitoring_runs.order_by("-started_at").first()
    if not limits.historical_data_access:
        qs = qs.filter(monitoring_run=latest_run) if latest_run else qs.none()
        explicit_base_filter = Q(monitoring_run=latest_run) if latest_run else Q(pk__isnull=True)
    else:
        explicit_base_filter = Q()

    # Summary counts strictly for verified explicit answer citations (deduplicated per response)
    explicit_qs = Citation.objects.filter(
        monitoring_run__business=business,
        is_explicit_citation=True,
        is_duplicate_in_response=False,
    ).filter(explicit_base_filter)
    retrieved_only_count = Citation.objects.filter(
        monitoring_run__business=business,
        is_explicit_citation=False,
        is_duplicate_in_response=False,
    ).filter(explicit_base_filter).count()
    legacy_unknown_count = Citation.objects.filter(
        monitoring_run__business=business,
        is_explicit_citation__isnull=True,
        is_duplicate_in_response=False,
    ).filter(explicit_base_filter).count()
    totals = {
        "customer": explicit_qs.filter(classification=Citation.CLASS_CUSTOMER).count(),
        "competitor": explicit_qs.filter(classification=Citation.CLASS_COMPETITOR).count(),
        "external": explicit_qs.filter(classification=Citation.CLASS_EXTERNAL).count(),
        "retrieved_only": retrieved_only_count,
        "legacy_unknown": legacy_unknown_count,
    }

    # Frequently cited URLs (explicit answer citations only)
    top_urls = list(
        explicit_qs.values("original_url", "normalized_domain", "page_title", "classification")
        .annotate(
            total_citations=Count("id"),
            openai_count=Count("id", filter=Q(platform="openai")),
            gemini_count=Count("id", filter=Q(platform="gemini")),
        )
        .order_by("-total_citations")[:20]
    )

    # Platform-wise explicit customer citation trend across latest 12 runs (or latest run only if restricted)
    if limits.historical_data_access:
        runs = list(reversed(list(business.monitoring_runs.order_by("-started_at")[:12])))
    else:
        runs = [latest_run] if latest_run else []
    trend_labels = [r.started_at.strftime("%d %b") for r in runs]
    oa_cust = [explicit_qs.filter(monitoring_run=r, platform="openai", classification=Citation.CLASS_CUSTOMER).count() for r in runs]
    gm_cust = [explicit_qs.filter(monitoring_run=r, platform="gemini", classification=Citation.CLASS_CUSTOMER).count() for r in runs]
    trend_data = {"labels": trend_labels, "openai_customer": oa_cust, "gemini_customer": gm_cust}

    page_obj = Paginator(qs.order_by("-cited_at"), 25).get_page(request.GET.get("page"))

    return render(
        request,
        "dashboard/citations.html",
        {
            "business": business,
            "totals": totals,
            "top_urls": top_urls,
            "page_obj": page_obj,
            "platform_filter": platform_filter,
            "class_filter": class_filter,
            "tier_filter": tier_filter,
            "query": q,
            "trend_data": trend_data,
            "citation_definition": CITATION_DEFINITION,
        },
    )


@customer_required
def switch_business(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect("dashboard:overview")
