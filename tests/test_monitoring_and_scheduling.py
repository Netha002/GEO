"""Tests for monitoring runs, duplicate scheduled execution prevention, and partial API failure isolation."""
import pytest

from apps.monitoring.models import AIProviderSetting, MonitoringRun, ProviderExecution, WeeklyMetric
from apps.monitoring.services.monitoring_orchestrator import (
    DuplicateScheduledRunError,
    create_monitoring_run,
    run_monitoring_synchronously,
)
from integrations.base_provider import ProviderTimeoutError
from integrations.provider_factory import ProviderFactory


@pytest.fixture(autouse=True)
def _enable_openai_for_monitoring_tests(db):
    """Legacy multi-provider monitoring tests explicitly opt OpenAI on."""
    AIProviderSetting.objects.update_or_create(provider="openai", defaults={"is_enabled": True})
    AIProviderSetting.objects.update_or_create(provider="gemini", defaults={"is_enabled": True})


@pytest.mark.django_db
def test_duplicate_scheduled_run_prevented(business_a):
    run1 = create_monitoring_run(
        business=business_a,
        trigger_type=MonitoringRun.TRIGGER_SCHEDULED,
        platforms=["openai", "gemini"],
        period_key="2026-W51",
    )
    assert run1.planned_executions == 4  # 2 prompts x 2 platforms

    with pytest.raises(DuplicateScheduledRunError):
        create_monitoring_run(
            business=business_a,
            trigger_type=MonitoringRun.TRIGGER_SCHEDULED,
            platforms=["openai", "gemini"],
            period_key="2026-W51",
        )


@pytest.mark.django_db
def test_partial_provider_failure_does_not_block_other_provider(business_a, monkeypatch):
    orig_get_provider = ProviderFactory.get_provider

    class FailingOpenAI:
        platform_name = "openai"
        model = "gpt-4o-mini"

        def execute_question(self, *args, **kwargs):
            raise ProviderTimeoutError("Simulated OpenAI timeout")

    def fake_get_provider(platform, **kwargs):
        if platform == "openai":
            return FailingOpenAI()
        return orig_get_provider(platform, mode="mock")

    monkeypatch.setattr(ProviderFactory, "get_provider", classmethod(lambda cls, p, **kw: fake_get_provider(p, **kw)))

    run = create_monitoring_run(business=business_a, platforms=["openai", "gemini"])
    finished = run_monitoring_synchronously(run, provider_mode="mock")

    assert finished.status == MonitoringRun.STATUS_PARTIAL
    assert finished.completed_executions == 2  # Gemini succeeded
    assert finished.failed_executions == 2     # OpenAI timed out
    assert finished.executions.filter(platform="gemini", status=ProviderExecution.STATUS_SUCCESS).count() == 2
    assert finished.executions.filter(platform="openai", status=ProviderExecution.STATUS_TIMEOUT).count() == 2

    # Weekly metrics saved separately with OpenAI denominator = 0 (None rate, never invented)
    oa_metric = WeeklyMetric.objects.get(monitoring_run=finished, platform="openai")
    gm_metric = WeeklyMetric.objects.get(monitoring_run=finished, platform="gemini")
    assert oa_metric.valid_responses == 0
    assert oa_metric.brand_mention_rate is None
    assert gm_metric.valid_responses == 2
    assert gm_metric.brand_mention_rate is not None
