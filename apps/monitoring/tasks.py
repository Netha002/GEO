"""Celery background tasks for GEO monitoring execution and weekly scheduled sweeps.

Retry strategy (single layer):
- Providers execute exactly ONE API attempt per call (`max_retries=0`, OpenAI SDK `max_retries=0`).
- `execute_single_execution_task` uses Celery's `autoretry_for` with exponential backoff + jitter.
- `execute_monitoring_run_task` does NOT use Celery autoretry; it performs a single bounded
  loop per execution (`MAX_MONITORING_RETRIES` retries after the initial attempt).
- Every `ProviderExecution` is claimed atomically before calling the provider so task redelivery
  or concurrent workers cannot double-execute or double-count usage.
- A `MonitoringRun` is finalized ONLY when every execution reaches a terminal state; locked /
  running / pending executions are NEVER silently treated as completed.
"""
from __future__ import annotations

import logging
import random
import time
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.plans import PlanLimitError, check_monitoring_frequency, get_plan_limits
from apps.monitoring.models import MonitoringRun, MonitoringSchedule, ProviderExecution
from apps.monitoring.services.monitoring_orchestrator import (
    DuplicateScheduledRunError,
    FAILED_EXECUTION_STATUSES,
    ProviderExecutionInProgressError,
    TERMINAL_RUN_STATUSES,
    create_monitoring_run,
    execute_single_provider_execution,
    finalize_monitoring_run,
    recover_stale_executions,
    scheduled_occurrence_key,
)
from apps.monitoring.services.provider_availability import get_selectable_providers
from apps.subscriptions.credit_services import (
    ensure_period_credit_grant,
    expire_due_credit_balances,
    recover_abandoned_credit_reservations,
    release_execution_credits,
)
from integrations.base_provider import ProviderRateLimitError, ProviderTimeoutError

logger = logging.getLogger(__name__)


def _retry_sleep_seconds(retry_index: int) -> float:
    """Bounded exponential backoff with light jitter for single-layer task retries."""
    base = min(2 ** retry_index, 30)
    return base + random.uniform(0.0, 0.5)


@shared_task(
    bind=True,
    autoretry_for=(ProviderRateLimitError, ProviderTimeoutError),
    retry_backoff=True,
    retry_backoff_max=120,
    retry_jitter=True,
    max_retries=3,
)
def execute_single_execution_task(self, execution_id: int) -> dict:
    """Execute one question x platform request idempotently with Celery-managed transient retries."""
    execution = ProviderExecution.objects.select_related(
        "monitoring_run__business", "prompt"
    ).get(pk=execution_id)

    max_retries = max(0, int(getattr(settings, "MAX_MONITORING_RETRIES", 2)))
    max_attempts = max_retries + 1

    if execution.status == ProviderExecution.STATUS_SUCCESS:
        finalize_monitoring_run(execution.monitoring_run)
        return {"execution_id": execution.id, "status": execution.status, "skipped_locked": False}

    # Respect retry limits across recovery sweeps and Celery redeliveries.
    if execution.status != ProviderExecution.STATUS_RUNNING and execution.attempt_count >= max_attempts:
        if execution.status == ProviderExecution.STATUS_PENDING:
            now = timezone.now()
            note = f"Execution reached max attempts ({execution.attempt_count}/{max_attempts}); marked timeout."
            with transaction.atomic():
                updated = ProviderExecution.objects.filter(
                    pk=execution.id,
                    status=ProviderExecution.STATUS_PENDING,
                ).update(
                    status=ProviderExecution.STATUS_TIMEOUT,
                    locked_at=None,
                    lock_token=None,
                    executed_at=now,
                    updated_at=now,
                    error_message=note[:2000],
                )
                if updated:
                    from apps.monitoring.models import APIUsageLog

                    APIUsageLog.objects.update_or_create(
                        execution=execution,
                        attempt_number=execution.attempt_count or 1,
                        defaults={
                            "business": execution.monitoring_run.business,
                            "monitoring_run": execution.monitoring_run,
                            "platform": execution.platform,
                            "model_identifier": execution.model_identifier,
                            "status": ProviderExecution.STATUS_TIMEOUT,
                            "error_summary": note[:500],
                            "logged_at": now,
                        },
                    )
        execution.refresh_from_db(fields=["status"])
        finalize_monitoring_run(execution.monitoring_run)
        return {"execution_id": execution.id, "status": execution.status, "skipped_locked": False}

    delay = float(getattr(settings, "MONITORING_RATE_LIMIT_DELAY_SECONDS", 0.0))
    if delay > 0 and getattr(settings, "AI_PROVIDER_MODE", "mock") == "live":
        time.sleep(delay)

    try:
        result_exec = execute_single_provider_execution(execution, raise_on_locked=True)
    except ProviderExecutionInProgressError:
        logger.info("Skipping locked execution %s on task delivery (in_progress).", execution_id)
        return {"execution_id": execution_id, "status": ProviderExecution.STATUS_RUNNING, "skipped_locked": True}
    except (ProviderRateLimitError, ProviderTimeoutError):
        execution.refresh_from_db(fields=["attempt_count", "status"])
        if execution.attempt_count >= max_attempts or self.request.retries >= self.max_retries:
            release_execution_credits(execution, reason="Retries exhausted")
            finalize_monitoring_run(execution.monitoring_run)
            return {"execution_id": execution.id, "status": execution.status, "skipped_locked": False}
        raise

    # Safely attempt finalization; finalize_monitoring_run is a no-op if any execution is still non-terminal.
    finalize_monitoring_run(result_exec.monitoring_run)
    return {"execution_id": result_exec.id, "status": result_exec.status, "skipped_locked": False}


@shared_task(bind=True)
def execute_monitoring_run_task(self, run_id: int) -> dict:
    """Run all planned provider executions for a MonitoringRun with single-layer bounded retries."""
    with transaction.atomic():
        run = MonitoringRun.objects.select_for_update(of=("self",)).select_related("business").get(pk=run_id)
        if run.status in TERMINAL_RUN_STATUSES and run.completed_at is not None:
            has_non_terminal = run.executions.filter(
                status__in=[ProviderExecution.STATUS_PENDING, ProviderExecution.STATUS_RUNNING]
            ).exists()
            if not has_non_terminal:
                logger.info("Skipping already finalized MonitoringRun %s (status=%s)", run.id, run.status)
                return {
                    "run_id": run.id,
                    "status": run.status,
                    "completed": run.completed_executions,
                    "failed": run.failed_executions,
                    "non_terminal": 0,
                }
        run.status = MonitoringRun.STATUS_RUNNING
        run.save(update_fields=["status"])

    global_max_retries = max(0, int(getattr(settings, "MAX_MONITORING_RETRIES", 2)))
    plan_limits = get_plan_limits(run.business.owner, business=run.business)
    max_retries = min(global_max_retries, max(0, int(plan_limits.max_retry_attempts)))
    max_attempts = max_retries + 1  # 1 initial attempt + bounded retries
    delay = float(getattr(settings, "MONITORING_RATE_LIMIT_DELAY_SECONDS", 0.5))

    execution_ids = list(run.executions.order_by("id").values_list("id", flat=True))
    locked_skipped = 0

    for execution_id in execution_ids:
        execution = ProviderExecution.objects.select_related(
            "monitoring_run__business", "prompt"
        ).get(pk=execution_id)
        if execution.status == ProviderExecution.STATUS_SUCCESS:
            continue

        for attempt_idx in range(max_attempts):
            try:
                execute_single_provider_execution(execution, raise_on_locked=True)
                break
            except ProviderExecutionInProgressError:
                locked_skipped += 1
                logger.info(
                    "Execution %s is actively locked by another worker; not treating as completed.",
                    execution_id,
                )
                break
            except (ProviderRateLimitError, ProviderTimeoutError) as exc:
                logger.warning(
                    "Transient failure on execution %s (attempt %s/%s): %s",
                    execution_id,
                    attempt_idx + 1,
                    max_attempts,
                    exc,
                )
                if attempt_idx + 1 < max_attempts:
                    time.sleep(_retry_sleep_seconds(attempt_idx))
                else:
                    # Exhausted retries; failure already persisted on execution. Release reserved credit.
                    release_execution_credits(execution, reason="Retries exhausted")
                    break
            except Exception as exc:
                logger.exception("Unhandled failure on execution %s: %s", execution_id, exc)
                break

        if delay > 0 and getattr(settings, "AI_PROVIDER_MODE", "mock") == "live":
            time.sleep(delay)

        # Keep live progress updated for HTMX polling (never writes terminal run status here)
        done_ok = run.executions.filter(status=ProviderExecution.STATUS_SUCCESS).count()
        done_fail = run.executions.filter(status__in=FAILED_EXECUTION_STATUSES).count()
        MonitoringRun.objects.filter(pk=run.id).update(
            completed_executions=done_ok,
            failed_executions=done_fail,
        )

    finalized = finalize_monitoring_run(run)
    non_terminal = finalized.executions.filter(
        status__in=[ProviderExecution.STATUS_PENDING, ProviderExecution.STATUS_RUNNING]
    ).count()
    return {
        "run_id": finalized.id,
        "status": finalized.status,
        "completed": finalized.completed_executions,
        "failed": finalized.failed_executions,
        "non_terminal": non_terminal,
        "locked_skipped": locked_skipped,
    }


def _advance_schedule(schedule: MonitoringSchedule, now) -> None:
    """Advance `next_run_at` to the next scheduled slot so schedules never stay permanently overdue."""
    schedule.next_run_at = schedule.compute_next_run(now)
    schedule.save(update_fields=["next_run_at", "updated_at"])


@shared_task
def run_scheduled_weekly_monitoring() -> dict:
    """Periodic Celery Beat task dispatching due schedules for Weekly, Every 3 Days, Daily, or custom intervals.

    - Uses frequency-aware UTC occurrence keys so Daily and Every 3 Days schedules run multiple times
      within the same week without false duplicate blocking.
    - Handles missed/delayed occurrences by executing once for the due slot and advancing `next_run_at`
      to the next future UTC slot strictly after `now`.
    - Enforces each business's effective plan frequency, allowed platforms, and monthly execution quota.
    """
    now = timezone.now()
    due_schedules = list(
        MonitoringSchedule.objects.select_related("business__owner")
        .filter(is_enabled=True, business__is_active=True)
        .filter(next_run_at__lte=now)
    )

    dispatched = []
    skipped = []
    dispatch_failed = []
    occurrence_keys = {}

    for schedule in due_schedules:
        business = schedule.business
        occurrence_dt = schedule.next_run_at or now
        period_key = scheduled_occurrence_key(schedule, occurrence_dt)
        occurrence_keys[business.id] = period_key

        try:
            check_monitoring_frequency(business.owner, schedule.frequency_days, business=business)
            available_for_biz = set(get_selectable_providers(business.owner, business=business))
            sched_platforms = [
                str(p).strip().lower()
                for p in (schedule.enabled_platforms or [])
                if str(p).strip().lower() in available_for_biz
            ]
            if not sched_platforms:
                # Never silently dispatch a disabled provider; skip cleanly and advance schedule.
                logger.warning(
                    "Skipping scheduled run for business %s: no enabled/available providers match schedule %s.",
                    business.id,
                    schedule.enabled_platforms,
                )
                _advance_schedule(schedule, now)
                skipped.append(business.id)
                continue
            run = create_monitoring_run(
                business=business,
                trigger_type=MonitoringRun.TRIGGER_SCHEDULED,
                platforms=sched_platforms,
                period_key=period_key,
                notes=f"Scheduled run ({period_key}, every {schedule.frequency_days}d)",
            )
        except DuplicateScheduledRunError:
            logger.info(
                "Duplicate scheduled run already exists for business %s in %s; advancing schedule.",
                business.id,
                period_key,
            )
            _advance_schedule(schedule, now)
            skipped.append(business.id)
            continue
        except (PlanLimitError, ValueError) as exc:
            logger.warning(
                "Skipping scheduled run for business %s: %s; advancing schedule.",
                business.id,
                exc,
            )
            _advance_schedule(schedule, now)
            skipped.append(business.id)
            continue

        try:
            execute_monitoring_run_task.delay(run.id)
        except Exception as exc:
            logger.exception(
                "Failed to queue scheduled MonitoringRun %s for business %s: %s",
                run.id,
                business.id,
                exc,
            )
            # Mark orphaned pending run and its executions failed and clear period_key so next retry is not blocked
            # and stale recovery does not re-dispatch executions for a cleared occurrence.
            fail_ts = timezone.now()
            fail_msg = f"Queue dispatch failed for occurrence {period_key}: {str(exc)[:500]}"
            with transaction.atomic():
                MonitoringRun.objects.filter(pk=run.id).update(
                    status=MonitoringRun.STATUS_FAILED,
                    period_key="",
                    failed_executions=run.planned_executions,
                    completed_at=fail_ts,
                    notes=fail_msg,
                )
                ProviderExecution.objects.filter(
                    monitoring_run_id=run.id,
                    status=ProviderExecution.STATUS_PENDING,
                ).update(
                    status=ProviderExecution.STATUS_FAILED,
                    locked_at=None,
                    lock_token=None,
                    executed_at=fail_ts,
                    updated_at=fail_ts,
                    error_message=fail_msg[:2000],
                )
            for ex in run.executions.all():
                release_execution_credits(ex, reason="Queue dispatch failed")
            dispatch_failed.append(business.id)
            continue

        _advance_schedule(schedule, now)
        dispatched.append(run.id)

    return {
        "dispatched_runs": dispatched,
        "skipped_businesses": skipped,
        "dispatch_failed_businesses": dispatch_failed,
        "occurrence_keys": occurrence_keys,
    }


@shared_task
def recover_stale_monitoring_executions() -> dict:
    """Periodic Celery Beat task recovering abandoned RUNNING/PENDING executions, unfinalized runs, and partial metrics."""
    summary = recover_stale_executions()
    expired_credits = expire_due_credit_balances()
    settled_credits = recover_abandoned_credit_reservations()
    summary["expired_credit_balances"] = expired_credits
    summary["settled_abandoned_credits"] = settled_credits
    dispatch_ids = list(
        dict.fromkeys(
            list(summary.get("requeued_executions", []))
            + list(summary.get("pending_dispatched_executions", []))
        )
    )
    dispatch_succeeded: list[int] = []
    dispatch_failed: list[int] = []
    for exec_id in dispatch_ids:
        try:
            execute_single_execution_task.delay(exec_id)
            dispatch_succeeded.append(exec_id)
        except Exception:
            # Leave execution in PENDING so the next scheduled recovery sweep picks it up automatically.
            dispatch_failed.append(exec_id)
            logger.exception("Failed to dispatch recovered execution %s; will retry on next recovery sweep.", exec_id)
    summary["dispatch_succeeded"] = dispatch_succeeded
    summary["dispatch_failed"] = dispatch_failed
    return summary


@shared_task
def reconcile_credit_periods_and_balances() -> dict:
    """Scheduled idempotent task handling subscription expiry, credit period grants/expiries, and abandoned reservations.

    Keeps Admin and Customer dashboard GET views strictly read-only.
    """
    from apps.subscriptions.models import CustomerSubscription
    from apps.subscriptions.services import sync_expired_subscriptions

    today = timezone.localdate()
    expired_subs = sync_expired_subscriptions(today=today)
    expired_bals = expire_due_credit_balances(today=today)

    active_subs = list(
        CustomerSubscription.objects.filter(
            is_current=True,
            status=CustomerSubscription.STATUS_ACTIVE,
            start_date__lte=today,
            expiry_date__gte=today,
        )
        .exclude(scope=CustomerSubscription.SCOPE_BUSINESS, business__isnull=True)
        .select_related("plan", "business", "customer")
    )
    granted_checked = 0
    for sub in active_subs:
        if ensure_period_credit_grant(sub, ref_date=today) is not None:
            granted_checked += 1

    settled = recover_abandoned_credit_reservations()
    return {
        "expired_subscriptions": expired_subs,
        "expired_credit_balances": expired_bals,
        "active_period_balances_verified": granted_checked,
        "settled_abandoned_credits": settled,
    }
