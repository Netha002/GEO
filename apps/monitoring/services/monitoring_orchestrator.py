"""Monitoring run orchestration, execution persistence, metric snapshots, and historical comparisons."""
from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta, timezone as dt_timezone
from typing import Optional

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.utils import timezone

from apps.accounts.plans import (
    PlanLimitError,
    check_allowed_platforms,
    check_monitoring_frequency,
    check_monthly_execution_quota,
)
from apps.businesses.models import Business
from apps.monitoring.models import (
    AIResponse,
    APIUsageLog,
    BrandMention,
    Citation,
    MonitoringRun,
    MonitoringSchedule,
    ProviderExecution,
    WeeklyMetric,
)
from apps.monitoring.services.brand_analyzer import BrandTarget, analyze_answer_brands
from apps.monitoring.services.citation_analyzer import CompetitorDomain, analyze_citations
from apps.monitoring.services.visibility_engine import (
    ExecutionRecord,
    METHODOLOGY_VERSION,
    calculate_visibility,
)
from apps.prompts.models import GeoPrompt, PromptSetVersion
from integrations.base_provider import (
    ExecutionStatus,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from integrations.provider_factory import ProviderFactory

logger = logging.getLogger(__name__)


class DuplicateScheduledRunError(Exception):
    """Raised when a scheduled run already exists for the target business and ISO week."""


class ProviderExecutionInProgressError(RuntimeError):
    """Raised when another active worker currently holds the lock on a ProviderExecution."""


FAILED_EXECUTION_STATUSES = frozenset({
    ProviderExecution.STATUS_FAILED,
    ProviderExecution.STATUS_RATE_LIMITED,
    ProviderExecution.STATUS_TIMEOUT,
})
TERMINAL_EXECUTION_STATUSES = frozenset({
    ProviderExecution.STATUS_SUCCESS,
    ProviderExecution.STATUS_FAILED,
    ProviderExecution.STATUS_RATE_LIMITED,
    ProviderExecution.STATUS_TIMEOUT,
})
TERMINAL_RUN_STATUSES = frozenset({
    MonitoringRun.STATUS_COMPLETED,
    MonitoringRun.STATUS_PARTIAL,
    MonitoringRun.STATUS_FAILED,
})


def iso_week_key(dt=None) -> str:
    now = (dt or timezone.now()).astimezone(dt_timezone.utc)
    iso_year, iso_week, _ = now.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def scheduled_occurrence_key(schedule: MonitoringSchedule, occurrence_dt=None) -> str:
    """Build a deterministic, unique occurrence identifier respecting schedule frequency in UTC.

    - Weekly (7 days): `YYYY-Www` (matches legacy weekly keys and prevents duplicate weekly runs).
    - Daily (1 day): `D-YYYY-MM-DD` (allows consecutive daily runs within the same week).
    - Every N days (e.g. 3 days): `P{N}D-YYYY-MM-DDTHH` (allows multiple runs per week while blocking
      duplicate dispatch of the same occurrence).
    """
    raw_dt = occurrence_dt or schedule.next_run_at or timezone.now()
    utc_dt = raw_dt.astimezone(dt_timezone.utc)
    freq = max(1, int(schedule.frequency_days or 7))
    if freq == 7:
        return iso_week_key(utc_dt)
    if freq == 1:
        return f"D-{utc_dt.strftime('%Y-%m-%d')}"
    return f"P{freq}D-{utc_dt.strftime('%Y-%m-%dT%H')}"


def week_bounds_for_date(d: date) -> tuple[date, date]:
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=6)


def _country_to_iso2(country_name: str) -> str:
    mapping = {
        "india": "IN",
        "united states": "US",
        "usa": "US",
        "united kingdom": "GB",
        "uk": "GB",
        "canada": "CA",
        "australia": "AU",
        "singapore": "SG",
        "uae": "AE",
        "united arab emirates": "AE",
    }
    cleaned = (country_name or "").strip().lower()
    if len(cleaned) == 2:
        return cleaned.upper()
    return mapping.get(cleaned, "")


def create_monitoring_run(
    business: Business,
    *,
    triggered_by=None,
    trigger_type: str = MonitoringRun.TRIGGER_MANUAL,
    platforms: Optional[list[str]] = None,
    period_key: str = "",
    started_at=None,
    is_demo_data: bool = False,
    notes: str = "",
) -> MonitoringRun:
    """Create an immutable MonitoringRun and its planned ProviderExecution rows."""
    active_platforms = check_allowed_platforms(
        business.owner,
        platforms or ["openai", "gemini"],
        business=business,
    )

    # Require an approved prompt set version; fallback to snapshotting active prompts if none approved yet
    prompt_version = (
        business.prompt_set_versions.filter(is_approved=True, is_current=True).first()
        or business.prompt_set_versions.filter(is_approved=True).order_by("-version_number").first()
    )
    active_prompts = list(business.geo_prompts.filter(is_active=True).order_by("display_order", "id"))
    if not prompt_version:
        if not active_prompts:
            raise ValueError("Add and activate at least one GEO benchmark question before starting monitoring.")
        prompt_version = PromptSetVersion.create_approved_snapshot(
            business=business,
            user=triggered_by,
            label="Auto-approved Initial Benchmark",
        )

    snapshot_items = prompt_version.prompts_snapshot or []
    prompt_map = {p.id: p for p in business.geo_prompts.all()}
    if not snapshot_items:
        snapshot_items = [
            {
                "prompt_id": p.id,
                "question_text": p.question_text,
                "category": p.category,
            }
            for p in active_prompts
        ]

    if trigger_type == MonitoringRun.TRIGGER_SCHEDULED and not period_key:
        period_key = iso_week_key(started_at)

    if trigger_type == MonitoringRun.TRIGGER_SCHEDULED and period_key:
        if MonitoringRun.objects.filter(
            business=business, trigger_type=MonitoringRun.TRIGGER_SCHEDULED, period_key=period_key
        ).exists():
            raise DuplicateScheduledRunError(
                f"Scheduled monitoring run already exists for {business.name} in period {period_key}."
            )

    planned = len(snapshot_items) * len(active_platforms)
    run_start = started_at or timezone.now()

    check_monthly_execution_quota(business.owner, planned, business=business, now=run_start)

    try:
        with transaction.atomic():
            run = MonitoringRun.objects.create(
                business=business,
                prompt_set_version=prompt_version,
                trigger_type=trigger_type,
                status=MonitoringRun.STATUS_PENDING,
                period_key=period_key,
                planned_executions=planned,
                is_demo_data=is_demo_data or business.is_demo_data,
                triggered_by=triggered_by,
                started_at=run_start,
                notes=notes,
            )

            created_ts = timezone.now()
            executions = []
            for item in snapshot_items:
                prompt_obj = prompt_map.get(item.get("prompt_id"))
                for platform in active_platforms:
                    executions.append(
                        ProviderExecution(
                            monitoring_run=run,
                            prompt=prompt_obj,
                            prompt_text_snapshot=item["question_text"],
                            prompt_category_snapshot=item.get("category", "service"),
                            platform=platform,
                            status=ProviderExecution.STATUS_PENDING,
                            updated_at=created_ts,
                        )
                    )
            ProviderExecution.objects.bulk_create(executions)
    except IntegrityError as exc:
        raise DuplicateScheduledRunError(
            f"Duplicate scheduled monitoring run blocked for {business.name} ({period_key})."
        ) from exc

    return run


def _execution_lock_timeout_seconds() -> int:
    oa_t = int(getattr(settings, "OPENAI_TIMEOUT_SECONDS", 60))
    gm_t = int(getattr(settings, "GEMINI_TIMEOUT_SECONDS", 60))
    return max(max(oa_t, gm_t) * 2, 180)


def _pending_recovery_timeout_seconds() -> int:
    return max(_execution_lock_timeout_seconds(), 300)


def _claim_provider_execution(execution_id: int) -> tuple[Optional[ProviderExecution], Optional[int], str]:
    """Atomically claim a ProviderExecution using both `select_for_update` and a conditional UPDATE.

    Using a conditional UPDATE inside `transaction.atomic()` prevents duplicate concurrent
    claiming across multiple workers on both PostgreSQL (row lock) and SQLite (write lock).

    Returns:
        (execution, attempt_number, state) where state is one of:
        - "claimed": caller now owns execution and must call provider
        - "already_success": execution already completed successfully
        - "in_progress": another active worker holds a non-stale lock
    """
    now = timezone.now()
    stale_before = now - timedelta(seconds=_execution_lock_timeout_seconds())
    claim_token = uuid.uuid4()
    with transaction.atomic():
        ex = (
            ProviderExecution.objects.select_for_update(of=("self",))
            .select_related("monitoring_run__business", "prompt")
            .get(pk=execution_id)
        )
        if ex.status == ProviderExecution.STATUS_SUCCESS:
            return ex, None, "already_success"
        if ex.status == ProviderExecution.STATUS_RUNNING and ex.locked_at and ex.locked_at > stale_before:
            return ex, None, "in_progress"

        updated = (
            ProviderExecution.objects.filter(pk=execution_id)
            .filter(
                ~Q(status=ProviderExecution.STATUS_SUCCESS)
                & (
                    ~Q(status=ProviderExecution.STATUS_RUNNING)
                    | Q(locked_at__isnull=True)
                    | Q(locked_at__lte=stale_before)
                )
            )
            .update(
                status=ProviderExecution.STATUS_RUNNING,
                attempt_count=F("attempt_count") + 1,
                locked_at=now,
                lock_token=claim_token,
                updated_at=now,
            )
        )
        if updated == 0:
            ex.refresh_from_db(fields=["status", "attempt_count", "locked_at", "lock_token"])
            if ex.status == ProviderExecution.STATUS_SUCCESS:
                return ex, None, "already_success"
            return ex, None, "in_progress"

        ex.refresh_from_db(fields=["status", "attempt_count", "locked_at", "lock_token"])
        return ex, ex.attempt_count, "claimed"


def execute_single_provider_execution(
    execution: ProviderExecution,
    *,
    provider_mode: Optional[str] = None,
    run_seed: str = "",
    raise_on_locked: bool = False,
) -> ProviderExecution:
    """Execute one (question x platform) API request idempotently with single-layer provider call."""
    claimed_exec, current_attempt, state = _claim_provider_execution(execution.id)
    if state == "already_success":
        logger.info("Skipping already succeeded execution %s (idempotent no-op).", execution.id)
        return claimed_exec or execution
    if state == "in_progress":
        logger.info("Execution %s is currently locked by another active worker.", execution.id)
        if raise_on_locked:
            raise ProviderExecutionInProgressError(
                f"Execution {execution.id} is already running on another worker."
            )
        return claimed_exec or execution

    execution = claimed_exec
    claim_token = execution.lock_token
    run = execution.monitoring_run
    business = run.business

    effective_mode = (provider_mode or getattr(settings, "AI_PROVIDER_MODE", "mock")).lower()
    # Explicitly force max_retries=0 so Celery / orchestrator owns the single retry strategy.
    provider = ProviderFactory.get_provider(execution.platform, mode=effective_mode, max_retries=0)

    location_context = {
        "city": business.city,
        "state": business.state,
        "country": business.country,
        "country_code": _country_to_iso2(business.country),
    }

    active_competitors = list(business.competitors.filter(is_active=True))
    extra_context = {
        "business_name": business.name,
        "business_url": business.website_url,
        "city": business.city,
        "run_seed": run_seed or f"run-{run.id}",
        "competitors": [
            {"name": c.name, "website_url": c.website_url} for c in active_competitors
        ],
    }

    try:
        result = provider.execute_question(
            execution.prompt_text_snapshot,
            location_context=location_context,
            extra_context=extra_context,
        )
    except ProviderRateLimitError as exc:
        recorded = _record_execution_failure(
            execution,
            ProviderExecution.STATUS_RATE_LIMITED,
            str(exc),
            provider.model,
            attempt_number=current_attempt,
            lock_token=claim_token,
        )
        if not recorded:
            execution.refresh_from_db()
            return execution
        raise
    except ProviderTimeoutError as exc:
        recorded = _record_execution_failure(
            execution,
            ProviderExecution.STATUS_TIMEOUT,
            str(exc),
            provider.model,
            attempt_number=current_attempt,
            lock_token=claim_token,
        )
        if not recorded:
            execution.refresh_from_db()
            return execution
        raise
    except ProviderError as exc:
        recorded = _record_execution_failure(
            execution,
            ProviderExecution.STATUS_FAILED,
            str(exc),
            provider.model,
            attempt_number=current_attempt,
            lock_token=claim_token,
        )
        if not recorded:
            execution.refresh_from_db()
        return execution
    except Exception as exc:
        logger.exception("Unexpected error during execution %s", execution.id)
        recorded = _record_execution_failure(
            execution,
            ProviderExecution.STATUS_FAILED,
            str(exc),
            provider.model,
            attempt_number=current_attempt,
            lock_token=claim_token,
        )
        if not recorded:
            execution.refresh_from_db()
        return execution

    # Persist response, explicit citations, retrieved-only sources, brand mentions, and usage atomically
    # only if this worker still owns the execution claim (fenced by status, attempt_count, and lock_token).
    persist_ts = timezone.now()
    with transaction.atomic():
        locked_exec = ProviderExecution.objects.select_for_update().get(pk=execution.id)
        if (
            locked_exec.status != ProviderExecution.STATUS_RUNNING
            or claim_token is None
            or locked_exec.lock_token != claim_token
            or locked_exec.attempt_count != current_attempt
        ):
            logger.warning(
                "Discarding stale success result for execution %s (owner fenced: expected attempt=%s token=%s, actual status=%s attempt=%s token=%s).",
                execution.id,
                current_attempt,
                claim_token,
                locked_exec.status,
                locked_exec.attempt_count,
                locked_exec.lock_token,
            )
            return locked_exec

        updated = ProviderExecution.objects.filter(
            pk=execution.id,
            status=ProviderExecution.STATUS_RUNNING,
            lock_token=claim_token,
            attempt_count=current_attempt,
        ).update(
            status=ProviderExecution.STATUS_SUCCESS,
            model_identifier=result.model,
            search_executed=result.search_executed,
            latency_ms=result.latency_ms,
            error_message="",
            executed_at=result.execution_timestamp,
            locked_at=None,
            lock_token=None,
            updated_at=persist_ts,
        )
        if updated == 0:
            locked_exec.refresh_from_db()
            logger.warning(
                "Discarding stale success result for execution %s (fenced update affected 0 rows; actual status=%s attempt=%s).",
                execution.id,
                locked_exec.status,
                locked_exec.attempt_count,
            )
            return locked_exec

        locked_exec.refresh_from_db(
            fields=[
                "status",
                "model_identifier",
                "search_executed",
                "latency_ms",
                "error_message",
                "executed_at",
                "locked_at",
                "lock_token",
                "updated_at",
            ]
        )

        ai_response, _ = AIResponse.objects.update_or_create(
            execution=locked_exec,
            defaults={
                "answer_text": result.answer,
                "search_metadata": result.search_metadata,
                "raw_response": result.raw_response,
                "is_mock": result.is_mock,
            },
        )

        # Clear prior analysis on retry (never touches other executions)
        ai_response.citations.all().delete()
        ai_response.brand_mentions.all().delete()

        # 1. Citation analysis: persist explicit citations and retrieved-only sources separately
        comp_domains = [
            CompetitorDomain(competitor_id=c.id, name=c.name, website_url=c.website_url)
            for c in active_competitors
        ]
        explicit_items = list(result.citations or [])
        for item in explicit_items:
            item.is_explicit_citation = True
        analyzed_explicit = analyze_citations(
            explicit_items,
            customer_website_url=business.website_url,
            competitors=comp_domains,
        )
        explicit_norm_urls = {c.normalized_url for c in analyzed_explicit}

        retrieved_only_items = []
        for src in (result.retrieved_sources or []):
            src.is_explicit_citation = False
            retrieved_only_items.append(src)
        analyzed_retrieved = [
            c
            for c in analyze_citations(
                retrieved_only_items,
                customer_website_url=business.website_url,
                competitors=comp_domains,
            )
            if c.normalized_url not in explicit_norm_urls
        ]

        Citation.objects.bulk_create(
            [
                Citation(
                    ai_response=ai_response,
                    monitoring_run=run,
                    prompt=locked_exec.prompt,
                    platform=locked_exec.platform,
                    original_url=c.original_url,
                    normalized_url=c.normalized_url,
                    normalized_domain=c.normalized_domain,
                    page_title=c.page_title,
                    classification=c.classification,
                    competitor_id=c.matched_competitor_id,
                    source_type=c.source_type,
                    is_explicit_citation=c.is_explicit_citation,
                    has_supporting_segment=c.has_supporting_segment,
                    chunk_index=c.chunk_index,
                    snippet=c.snippet,
                    is_duplicate_in_response=c.is_duplicate_in_response,
                    cited_at=result.execution_timestamp,
                )
                for c in (analyzed_explicit + analyzed_retrieved)
            ]
        )

        # 2. Brand & Competitor analysis
        biz_target = BrandTarget(
            entity_type=BrandMention.ENTITY_BUSINESS,
            entity_id=business.id,
            canonical_name=business.name,
            aliases=list(business.aliases.values_list("alias_name", flat=True)),
        )
        comp_targets = [
            BrandTarget(
                entity_type=BrandMention.ENTITY_COMPETITOR,
                entity_id=c.id,
                canonical_name=c.name,
                aliases=list(c.alternative_names or []),
            )
            for c in active_competitors
        ]
        detections = analyze_answer_brands(result.answer, biz_target, comp_targets)
        BrandMention.objects.bulk_create(
            [
                BrandMention(
                    ai_response=ai_response,
                    monitoring_run=run,
                    prompt=locked_exec.prompt,
                    platform=locked_exec.platform,
                    entity_type=d.entity_type,
                    business=business if d.entity_type == BrandMention.ENTITY_BUSINESS else None,
                    competitor_id=d.entity_id if d.entity_type == BrandMention.ENTITY_COMPETITOR else None,
                    brand_name=d.brand_name,
                    matched_alias=d.matched_alias,
                    sentiment=d.sentiment_classification,
                    is_recommended=d.is_recommended,
                    position=d.position,
                    appearance_order=d.appearance_order,
                    position_type=d.position_type,
                    evidence_text=d.evidence_text,
                    match_count=d.match_count,
                    confidence=d.confidence,
                )
                for d in detections
            ]
        )

        # 3. Exact-once API Usage Log per (execution, attempt_number)
        APIUsageLog.objects.update_or_create(
            execution=locked_exec,
            attempt_number=current_attempt or locked_exec.attempt_count or 1,
            defaults={
                "business": business,
                "monitoring_run": run,
                "platform": locked_exec.platform,
                "model_identifier": result.model,
                "status": ExecutionStatus.SUCCESS.value,
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "total_tokens": result.usage.total_tokens,
                "search_calls": result.usage.search_calls,
                "latency_ms": result.latency_ms,
                "is_mock": result.is_mock,
                "error_summary": "",
                "logged_at": result.execution_timestamp,
            },
        )

        return locked_exec


def _record_execution_failure(
    execution: ProviderExecution,
    status: str,
    error_message: str,
    model_id: str,
    attempt_number: Optional[int] = None,
    lock_token=None,
) -> bool:
    now = timezone.now()
    with transaction.atomic():
        locked_exec = ProviderExecution.objects.select_for_update().get(pk=execution.id)
        if (
            locked_exec.status != ProviderExecution.STATUS_RUNNING
            or lock_token is None
            or attempt_number is None
            or locked_exec.lock_token != lock_token
            or locked_exec.attempt_count != attempt_number
        ):
            logger.warning(
                "Discarding stale failure (%s) for execution %s (owner fenced: expected attempt=%s token=%s, actual status=%s attempt=%s token=%s).",
                status,
                execution.id,
                attempt_number,
                lock_token,
                locked_exec.status,
                locked_exec.attempt_count,
                locked_exec.lock_token,
            )
            return False

        updated = ProviderExecution.objects.filter(
            pk=execution.id,
            status=ProviderExecution.STATUS_RUNNING,
            lock_token=lock_token,
            attempt_count=attempt_number,
        ).update(
            status=status,
            model_identifier=model_id,
            error_message=(error_message or "")[:2000],
            executed_at=now,
            locked_at=None,
            lock_token=None,
            updated_at=now,
        )
        if updated == 0:
            locked_exec.refresh_from_db()
            logger.warning(
                "Discarding stale failure (%s) for execution %s (fenced update affected 0 rows; actual status=%s attempt=%s).",
                status,
                execution.id,
                locked_exec.status,
                locked_exec.attempt_count,
            )
            return False

        APIUsageLog.objects.update_or_create(
            execution=locked_exec,
            attempt_number=attempt_number,
            defaults={
                "business": locked_exec.monitoring_run.business,
                "monitoring_run": locked_exec.monitoring_run,
                "platform": locked_exec.platform,
                "model_identifier": model_id,
                "status": status,
                "error_summary": (error_message or "")[:500],
                "logged_at": now,
            },
        )
    execution.status = status
    execution.model_identifier = model_id
    execution.error_message = (error_message or "")[:2000]
    execution.executed_at = now
    execution.locked_at = None
    execution.lock_token = None
    execution.updated_at = now
    return True


def build_execution_records(run: MonitoringRun) -> list[ExecutionRecord]:
    """Load ORM executions, mentions, and citations into framework-agnostic ExecutionRecord objects."""
    executions = (
        run.executions.select_related("prompt")
        .prefetch_related("ai_response__brand_mentions", "ai_response__citations")
        .all()
    )
    records: list[ExecutionRecord] = []
    for ex in executions:
        ai_resp = getattr(ex, "ai_response", None)
        biz_mentioned = False
        biz_recommended = False
        biz_sentiment = ""
        comp_mentions: set[str] = set()
        comp_recs: set[str] = set()
        cust_cited = False
        cited_urls: list[dict] = []
        retrieved_urls: list[dict] = []

        if ai_resp and ex.status == ProviderExecution.STATUS_SUCCESS:
            for m in ai_resp.brand_mentions.all():
                if m.entity_type == BrandMention.ENTITY_BUSINESS:
                    biz_mentioned = True
                    if m.is_recommended:
                        biz_recommended = True
                    biz_sentiment = m.sentiment
                elif m.entity_type == BrandMention.ENTITY_COMPETITOR:
                    comp_mentions.add(m.brand_name)
                    if m.is_recommended:
                        comp_recs.add(m.brand_name)

            for c in ai_resp.citations.all():
                entry = {
                    "url": c.original_url,
                    "domain": c.normalized_domain,
                    "title": c.page_title,
                    "classification": c.classification,
                    "source_type": c.source_type,
                    "has_supporting_segment": c.has_supporting_segment,
                }
                if c.is_explicit_citation is True:
                    if c.classification == Citation.CLASS_CUSTOMER:
                        cust_cited = True
                    cited_urls.append(entry)
                elif c.is_explicit_citation is False:
                    retrieved_urls.append(entry)
                # Legacy/unknown records (is_explicit_citation is None) are preserved in DB
                # but excluded from explicit answer citation rates.

        records.append(
            ExecutionRecord(
                execution_id=ex.id,
                prompt_id=ex.prompt_id or ex.id,
                prompt_text=ex.prompt_text_snapshot,
                platform=ex.platform,
                status=ex.status,
                search_executed=ex.search_executed,
                business_mentioned=biz_mentioned,
                business_recommended=biz_recommended,
                business_sentiment=biz_sentiment,
                customer_domain_cited=cust_cited,
                competitor_mentions=comp_mentions,
                competitor_recommendations=comp_recs,
                cited_urls=cited_urls,
                retrieved_urls=retrieved_urls,
            )
        )
    return records


def _expected_metric_platforms(executions: list[ProviderExecution]) -> set[str]:
    valid_plats = {
        WeeklyMetric.PLATFORM_OPENAI,
        WeeklyMetric.PLATFORM_GEMINI,
    }
    expected = {WeeklyMetric.PLATFORM_OVERALL}
    for ex in executions:
        if ex.platform in valid_plats:
            expected.add(ex.platform)
    return expected


def finalize_monitoring_run(
    run: MonitoringRun,
    *,
    preserve_existing_metrics: bool = False,
) -> MonitoringRun:
    """Atomically finalize a MonitoringRun AND persist its WeeklyMetric snapshots.

    Guarantees:
    - Run status transition (`completed` / `partial` / `failed`), `completed_at`,
      `WeeklyMetric` creation/update, and schedule `last_run_at` advancement happen
      inside a SINGLE `transaction.atomic()` block.
    - If metric calculation or persistence raises an error, the status transition
      rolls back so a run is never left `COMPLETED` without its required metrics.
    - When `preserve_existing_metrics=True` (used by recovery sweeps), existing
      `WeeklyMetric` rows are never overwritten and only missing expected platform
      rows are created without modifying terminal run timestamps or schedules.
    - A run with ANY `pending` or `running` execution is never finalized prematurely.
    """
    with transaction.atomic():
        locked_run = (
            MonitoringRun.objects.select_for_update(of=("self",))
            .select_related("business")
            .get(pk=run.id)
        )
        executions = list(locked_run.executions.select_for_update().all())
        total = len(executions)
        completed = sum(1 for e in executions if e.status == ProviderExecution.STATUS_SUCCESS)
        failed = sum(1 for e in executions if e.status in FAILED_EXECUTION_STATUSES)
        running = sum(1 for e in executions if e.status == ProviderExecution.STATUS_RUNNING)
        pending = sum(1 for e in executions if e.status == ProviderExecution.STATUS_PENDING)
        non_terminal = running + pending

        locked_run.completed_executions = completed
        locked_run.failed_executions = failed

        if total == 0:
            locked_run.status = MonitoringRun.STATUS_FAILED
            locked_run.completed_at = locked_run.completed_at or timezone.now()
            if "No executions planned." not in (locked_run.notes or ""):
                locked_run.notes = (locked_run.notes + "\n" if locked_run.notes else "") + "No executions planned."
            locked_run.save(
                update_fields=["completed_executions", "failed_executions", "status", "completed_at", "notes"]
            )
            return locked_run

        if non_terminal > 0:
            locked_run.status = (
                MonitoringRun.STATUS_RUNNING
                if (running > 0 or completed > 0 or failed > 0)
                else MonitoringRun.STATUS_PENDING
            )
            locked_run.completed_at = None
            locked_run.save(
                update_fields=["completed_executions", "failed_executions", "status", "completed_at"]
            )
            logger.info(
                "MonitoringRun %s not finalized yet (pending=%s, running=%s, completed=%s, failed=%s).",
                locked_run.id,
                pending,
                running,
                completed,
                failed,
            )
            return locked_run

        expected_platforms = _expected_metric_platforms(executions)
        existing_platforms = set(
            WeeklyMetric.objects.filter(monitoring_run=locked_run).values_list("platform", flat=True)
        )
        metrics_missing = not expected_platforms.issubset(existing_platforms)
        was_already_terminal = (
            locked_run.status in TERMINAL_RUN_STATUSES and locked_run.completed_at is not None
        )

        # True idempotent no-op ONLY when terminal, completed_at set, AND all required metrics exist
        if was_already_terminal and not metrics_missing:
            return locked_run

        if completed == total:
            final_status = MonitoringRun.STATUS_COMPLETED
        elif completed > 0 and failed > 0:
            final_status = MonitoringRun.STATUS_PARTIAL
        else:
            final_status = MonitoringRun.STATUS_FAILED

        # Calculate and persist metrics BEFORE marking run finalized (inside same transaction!)
        records = build_execution_records(locked_run)
        tracked_competitors = list(
            locked_run.business.competitors.filter(is_active=True).values_list("name", flat=True)
        )
        methodology_ver = getattr(settings, "CALCULATION_METHODOLOGY_VERSION", METHODOLOGY_VERSION)
        report = calculate_visibility(
            records,
            tracked_competitors=tracked_competitors,
            methodology_version=methodology_ver,
        )

        week_start, week_end = week_bounds_for_date(locked_run.started_at.date())
        buckets = {"overall": report.overall, **report.by_platform}
        now_ts = timezone.now()

        for platform_key, metrics in buckets.items():
            if platform_key not in expected_platforms:
                continue
            if preserve_existing_metrics and platform_key in existing_platforms:
                continue
            metric_defaults = {
                "week_start": week_start,
                "week_end": week_end,
                "methodology_version": report.methodology_version,
                "total_planned": metrics.total_planned,
                "valid_responses": metrics.valid_responses,
                "failed_executions": metrics.failed_executions,
                "valid_searchable_responses": metrics.valid_searchable_responses,
                "execution_success_rate": metrics.execution_success_rate.rate,
                "brand_mention_rate": metrics.brand_mention_rate.rate,
                "brand_mention_num": metrics.brand_mention_rate.numerator,
                "brand_mention_den": metrics.brand_mention_rate.denominator,
                "website_citation_rate": metrics.website_citation_rate.rate,
                "website_citation_num": metrics.website_citation_rate.numerator,
                "website_citation_den": metrics.website_citation_rate.denominator,
                "recommendation_rate": metrics.recommendation_rate.rate,
                "recommendation_num": metrics.recommendation_rate.numerator,
                "recommendation_den": metrics.recommendation_rate.denominator,
                "share_of_voice_rate": metrics.competitor_share_of_voice.rate,
                "share_of_voice_num": metrics.competitor_share_of_voice.numerator,
                "share_of_voice_den": metrics.competitor_share_of_voice.denominator,
                "competitor_breakdown": metrics.competitor_metrics,
                "calculated_at": now_ts,
            }
            if preserve_existing_metrics:
                WeeklyMetric.objects.get_or_create(
                    business=locked_run.business,
                    monitoring_run=locked_run,
                    platform=platform_key,
                    defaults=metric_defaults,
                )
            else:
                WeeklyMetric.objects.update_or_create(
                    business=locked_run.business,
                    monitoring_run=locked_run,
                    platform=platform_key,
                    defaults=metric_defaults,
                )

        if was_already_terminal and preserve_existing_metrics:
            # Pure missing-metric recovery: preserve original status, completed_at, and schedule.
            return locked_run

        locked_run.status = final_status
        locked_run.completed_at = locked_run.completed_at or now_ts
        locked_run.save(
            update_fields=["completed_executions", "failed_executions", "status", "completed_at"]
        )

        # Update schedule timestamps safely inside the same transaction
        schedule = MonitoringSchedule.objects.filter(business=locked_run.business).first()
        if schedule:
            update_fields = ["last_run_at", "updated_at"]
            schedule.last_run_at = locked_run.completed_at
            if locked_run.trigger_type == MonitoringRun.TRIGGER_SCHEDULED and schedule.is_enabled:
                candidate_next = schedule.compute_next_run(locked_run.completed_at)
                if schedule.next_run_at is None or candidate_next > schedule.next_run_at:
                    schedule.next_run_at = candidate_next
                    update_fields.append("next_run_at")
            schedule.save(update_fields=update_fields)

        return locked_run


def recover_stale_executions(*, now=None) -> dict:
    """Safely detect and recover abandoned RUNNING/PENDING executions, unfinalized runs, and partial metrics.

    - Never touches active executions whose `locked_at` is still fresh.
    - Never double-dispatches PENDING siblings of a run with an actively locked RUNNING execution.
    - Uses atomic conditional UPDATEs so concurrent recovery sweeps cannot conflict or duplicate work.
    - Resets stale RUNNING executions below `max_attempts` back to `pending` (with `updated_at=current`)
      for redispatch; picks up abandoned PENDING executions whose prior dispatch failed or worker died.
    - Marks executions that exhausted `max_attempts` as `timeout` with exact-once `APIUsageLog`.
    - Identifies non-terminal MonitoringRuns whose executions are all terminal and finalizes them.
    - Identifies terminal MonitoringRuns with missing OR partially missing expected `WeeklyMetric`
      rows (overall, openai, gemini per actual run executions) and creates only the missing rows
      while preserving all existing metric records.
    """
    current = now or timezone.now()
    stale_before = current - timedelta(seconds=_execution_lock_timeout_seconds())
    stale_pending_before = current - timedelta(seconds=_pending_recovery_timeout_seconds())
    max_retries = max(0, int(getattr(settings, "MAX_MONITORING_RETRIES", 2)))
    max_attempts = max_retries + 1

    running_candidate_ids = list(
        ProviderExecution.objects.filter(status=ProviderExecution.STATUS_RUNNING)
        .filter(Q(locked_at__isnull=True) | Q(locked_at__lte=stale_before))
        .values_list("id", flat=True)
    )

    requeued_ids: list[int] = []
    pending_dispatched_ids: list[int] = []
    timed_out_ids: list[int] = []
    affected_run_ids: set[int] = set()

    # 1. Recover stale RUNNING executions
    for exec_id in running_candidate_ids:
        with transaction.atomic():
            ex = (
                ProviderExecution.objects.select_for_update(of=("self",))
                .select_related("monitoring_run__business")
                .get(pk=exec_id)
            )
            if ex.status != ProviderExecution.STATUS_RUNNING:
                continue
            if ex.locked_at is not None and ex.locked_at > stale_before:
                continue

            stale_token = ex.lock_token
            if ex.attempt_count < max_attempts:
                note = f"Recovered stale RUNNING lock at {current.isoformat()} (attempt {ex.attempt_count}/{max_attempts}); requeued."
                updated = ProviderExecution.objects.filter(
                    pk=ex.id,
                    status=ProviderExecution.STATUS_RUNNING,
                    lock_token=stale_token,
                ).filter(Q(locked_at__isnull=True) | Q(locked_at__lte=stale_before)).update(
                    status=ProviderExecution.STATUS_PENDING,
                    locked_at=None,
                    lock_token=None,
                    updated_at=current,
                    error_message=note[:2000],
                )
                if updated:
                    requeued_ids.append(ex.id)
            else:
                note = f"Abandoned RUNNING execution exceeded lock timeout after {ex.attempt_count} attempt(s); marked timeout at {current.isoformat()}."
                updated = ProviderExecution.objects.filter(
                    pk=ex.id,
                    status=ProviderExecution.STATUS_RUNNING,
                    lock_token=stale_token,
                ).filter(Q(locked_at__isnull=True) | Q(locked_at__lte=stale_before)).update(
                    status=ProviderExecution.STATUS_TIMEOUT,
                    locked_at=None,
                    lock_token=None,
                    executed_at=current,
                    updated_at=current,
                    error_message=note[:2000],
                )
                if updated:
                    APIUsageLog.objects.update_or_create(
                        execution=ex,
                        attempt_number=ex.attempt_count or 1,
                        defaults={
                            "business": ex.monitoring_run.business,
                            "monitoring_run": ex.monitoring_run,
                            "platform": ex.platform,
                            "model_identifier": ex.model_identifier,
                            "status": ProviderExecution.STATUS_TIMEOUT,
                            "error_summary": note[:500],
                            "logged_at": current,
                        },
                    )
                    timed_out_ids.append(ex.id)
            affected_run_ids.add(ex.monitoring_run_id)

    # 2. Recover eligible abandoned PENDING executions (e.g., broker dispatch failed after requeue or initial create)
    runs_with_active_worker = set(
        ProviderExecution.objects.filter(
            status=ProviderExecution.STATUS_RUNNING,
            locked_at__gt=stale_before,
        ).values_list("monitoring_run_id", flat=True)
    )
    pending_candidate_ids = list(
        ProviderExecution.objects.filter(
            status=ProviderExecution.STATUS_PENDING,
            monitoring_run__status__in=[MonitoringRun.STATUS_PENDING, MonitoringRun.STATUS_RUNNING],
        )
        .filter(Q(locked_at__isnull=True) | Q(locked_at__lte=stale_before))
        .filter(
            Q(updated_at__lte=stale_pending_before)
            | (Q(updated_at__isnull=True) & Q(created_at__lte=stale_pending_before))
        )
        .exclude(monitoring_run_id__in=runs_with_active_worker)
        .exclude(id__in=requeued_ids)
        .values_list("id", flat=True)
    )

    for exec_id in pending_candidate_ids:
        with transaction.atomic():
            ex = (
                ProviderExecution.objects.select_for_update(of=("self",))
                .select_related("monitoring_run__business")
                .get(pk=exec_id)
            )
            if ex.status != ProviderExecution.STATUS_PENDING:
                continue
            if ex.monitoring_run.status not in (MonitoringRun.STATUS_PENDING, MonitoringRun.STATUS_RUNNING):
                continue
            if ex.locked_at is not None and ex.locked_at > stale_before:
                continue
            effective_pending_ts = ex.updated_at or ex.created_at
            if effective_pending_ts and effective_pending_ts > stale_pending_before:
                continue
            # Re-check active sibling inside transaction to avoid racing with sequential run worker
            if ProviderExecution.objects.filter(
                monitoring_run_id=ex.monitoring_run_id,
                status=ProviderExecution.STATUS_RUNNING,
                locked_at__gt=stale_before,
            ).exists():
                continue

            if ex.attempt_count < max_attempts:
                updated = ProviderExecution.objects.filter(
                    pk=ex.id,
                    status=ProviderExecution.STATUS_PENDING,
                ).filter(
                    Q(updated_at__lte=stale_pending_before)
                    | (Q(updated_at__isnull=True) & Q(created_at__lte=stale_pending_before))
                ).update(
                    locked_at=None,
                    lock_token=None,
                    updated_at=current,
                )
                if updated:
                    pending_dispatched_ids.append(ex.id)
                    affected_run_ids.add(ex.monitoring_run_id)
            else:
                note = f"Abandoned PENDING execution reached max attempts ({ex.attempt_count}/{max_attempts}); marked timeout at {current.isoformat()}."
                updated = ProviderExecution.objects.filter(
                    pk=ex.id,
                    status=ProviderExecution.STATUS_PENDING,
                ).update(
                    status=ProviderExecution.STATUS_TIMEOUT,
                    locked_at=None,
                    lock_token=None,
                    executed_at=current,
                    updated_at=current,
                    error_message=note[:2000],
                )
                if updated:
                    APIUsageLog.objects.update_or_create(
                        execution=ex,
                        attempt_number=ex.attempt_count or 1,
                        defaults={
                            "business": ex.monitoring_run.business,
                            "monitoring_run": ex.monitoring_run,
                            "platform": ex.platform,
                            "model_identifier": ex.model_identifier,
                            "status": ProviderExecution.STATUS_TIMEOUT,
                            "error_summary": note[:500],
                            "logged_at": current,
                        },
                    )
                    timed_out_ids.append(ex.id)
                    affected_run_ids.add(ex.monitoring_run_id)

    # 3. Identify non-terminal runs whose executions are ALL terminal (e.g., worker crashed before finalization)
    non_terminal_runs_all_done = (
        MonitoringRun.objects.filter(
            status__in=[MonitoringRun.STATUS_PENDING, MonitoringRun.STATUS_RUNNING]
        )
        .exclude(
            executions__status__in=[
                ProviderExecution.STATUS_PENDING,
                ProviderExecution.STATUS_RUNNING,
            ]
        )
        .values_list("id", flat=True)
    )
    affected_run_ids.update(non_terminal_runs_all_done)

    finalized_runs: list[int] = []
    for r_id in sorted(affected_run_ids):
        run = MonitoringRun.objects.filter(pk=r_id).first()
        if run:
            try:
                finalize_monitoring_run(run)
                finalized_runs.append(r_id)
            except Exception:
                logger.exception("Failed finalizing recovered MonitoringRun %s", r_id)

    # 4. Identify terminal runs with missing OR partially missing expected platform metrics
    recovered_metric_runs: list[int] = []
    terminal_candidates = (
        MonitoringRun.objects.filter(
            status__in=TERMINAL_RUN_STATUSES,
            planned_executions__gt=0,
        )
        .exclude(id__in=finalized_runs)
        .annotate(metric_count=Count("weekly_metrics__platform", distinct=True))
        .filter(metric_count__lt=len(WeeklyMetric.PLATFORM_CHOICES))
        .prefetch_related("executions", "weekly_metrics")
    )
    for cand in terminal_candidates:
        expected_platforms = _expected_metric_platforms(list(cand.executions.all()))
        existing_platforms = {m.platform for m in cand.weekly_metrics.all()}
        if not expected_platforms.issubset(existing_platforms):
            try:
                finalize_monitoring_run(cand, preserve_existing_metrics=True)
                recovered_metric_runs.append(cand.id)
                finalized_runs.append(cand.id)
            except Exception:
                logger.exception("Failed recovering partial metrics for MonitoringRun %s", cand.id)

    return {
        "requeued_executions": requeued_ids,
        "pending_dispatched_executions": pending_dispatched_ids,
        "timed_out_executions": timed_out_ids,
        "finalized_or_recovered_runs": finalized_runs,
        "recovered_metric_runs": recovered_metric_runs,
    }


def run_monitoring_synchronously(
    run: MonitoringRun,
    *,
    provider_mode: Optional[str] = None,
    run_seed: str = "",
) -> MonitoringRun:
    """Execute every planned question x platform sequentially with strict per-execution failure isolation."""
    run.status = MonitoringRun.STATUS_RUNNING
    run.save(update_fields=["status"])

    for execution in run.executions.all().order_by("id"):
        try:
            execute_single_provider_execution(
                execution,
                provider_mode=provider_mode,
                run_seed=run_seed or f"run-{run.id}",
                raise_on_locked=True,
            )
        except ProviderExecutionInProgressError:
            logger.info("Synchronous runner encountered locked execution %s; leaving run non-terminal.", execution.id)
            continue
        except (ProviderRateLimitError, ProviderTimeoutError):
            # Already recorded as failed/rate_limited/timeout; continue remaining executions so other provider completes!
            continue

    finalized = finalize_monitoring_run(run)
    run.status = finalized.status
    run.completed_executions = finalized.completed_executions
    run.failed_executions = finalized.failed_executions
    run.completed_at = finalized.completed_at
    return finalized


def compute_historical_deltas(
    business: Business,
    platform: str = WeeklyMetric.PLATFORM_OVERALL,
    reference_metric: Optional[WeeklyMetric] = None,
) -> dict:
    """Return latest metric plus true distinct-week WoW and ~28-day prior (4-week) MoM deltas.

    - `previous_week`: latest snapshot from the most recent *earlier distinct week*
      (`week_start < latest.week_start`), never an earlier run from the same week.
    - `previous_month`: latest snapshot from a week at least 28 days earlier
      (`week_start <= latest.week_start - 28 days`).
    """
    qs = (
        WeeklyMetric.objects.filter(business=business, platform=platform)
        .select_related("monitoring_run")
        .order_by("-week_start", "-calculated_at")
    )
    latest = reference_metric or qs.first()
    if not latest:
        return {
            "latest": None,
            "previous_week": None,
            "previous_month": None,
            "wow_deltas": {},
            "mom_deltas": {},
            "previous_week_label": "",
            "previous_month_label": "",
            "mom_comparison_basis": "vs. ~4 weeks prior (28+ days earlier)",
        }

    prev_week = qs.filter(week_start__lt=latest.week_start).first()
    target_month_date = latest.week_start - timedelta(days=28)
    prev_month = qs.filter(week_start__lte=target_month_date).first()

    def _diff(curr_val, old_val):
        if curr_val is None or old_val is None:
            return None
        return round(curr_val - old_val, 2)

    fields = [
        "brand_mention_rate",
        "website_citation_rate",
        "recommendation_rate",
        "share_of_voice_rate",
    ]
    wow = {f: _diff(getattr(latest, f), getattr(prev_week, f)) if prev_week else None for f in fields}
    mom = {f: _diff(getattr(latest, f), getattr(prev_month, f)) if prev_month else None for f in fields}

    return {
        "latest": latest,
        "previous_week": prev_week,
        "previous_month": prev_month,
        "wow_deltas": wow,
        "mom_deltas": mom,
        "previous_week_label": f"vs. wk of {prev_week.week_start.strftime('%d %b %Y')}" if prev_week else "",
        "previous_month_label": f"vs. wk of {prev_month.week_start.strftime('%d %b %Y')}" if prev_month else "",
        "mom_comparison_basis": "vs. ~4 weeks prior (28+ days earlier)",
    }
