"""Tests for versioned AI Visibility Calculation Engine enforcing all statistical rules."""
from apps.monitoring.services.visibility_engine import ExecutionRecord, calculate_visibility


def test_visibility_engine_rules_denominators_and_platform_separation():
    records = [
        # OpenAI: 2 valid (both searchable), 1 failed (must be excluded from denominators!)
        ExecutionRecord(
            execution_id=1, prompt_id=1, prompt_text="Q1", platform="openai", status="success",
            search_executed=True, business_mentioned=True, business_recommended=True,
            customer_domain_cited=True, competitor_mentions={"Apollo"}, competitor_recommendations={"Apollo"},
            cited_urls=[{"url": "https://deccanheartcare.in/a", "domain": "deccanheartcare.in", "title": "A", "classification": "customer"}],
        ),
        ExecutionRecord(
            execution_id=2, prompt_id=2, prompt_text="Q2", platform="openai", status="success",
            search_executed=True, business_mentioned=False, business_recommended=False,
            customer_domain_cited=False, competitor_mentions={"Apollo", "Yashoda"}, competitor_recommendations={"Yashoda"},
        ),
        ExecutionRecord(
            execution_id=3, prompt_id=3, prompt_text="Q3", platform="openai", status="failed",
            search_executed=False,
        ),
        # Gemini: 2 valid (1 searchable, 1 non-searchable without grounding)
        ExecutionRecord(
            execution_id=4, prompt_id=1, prompt_text="Q1", platform="gemini", status="success",
            search_executed=True, business_mentioned=True, business_recommended=False,
            customer_domain_cited=False, competitor_mentions={"Apollo"},
        ),
        ExecutionRecord(
            execution_id=5, prompt_id=2, prompt_text="Q2", platform="gemini", status="success",
            search_executed=False, business_mentioned=False, business_recommended=False,
            customer_domain_cited=False, competitor_mentions={"Yashoda"},
        ),
    ]

    report = calculate_visibility(records, tracked_competitors=["Apollo", "Yashoda"])

    # Overall: 4 valid out of 5 planned; 3 searchable
    assert report.overall.total_planned == 5
    assert report.overall.valid_responses == 4
    assert report.overall.failed_executions == 1
    assert report.overall.valid_searchable_responses == 3
    assert report.overall.execution_success_rate.rate == 80.0

    # Brand mention rate: 2 / 4 = 50%
    assert report.overall.brand_mention_rate.rate == 50.0
    assert report.overall.brand_mention_rate.denominator == 4

    # Website citation rate: 1 / 3 searchable = 33.33%
    assert report.overall.website_citation_rate.rate == 33.33
    assert report.overall.website_citation_rate.denominator == 3

    # Recommendation rate: 1 / 4 = 25% (mention != recommendation)
    assert report.overall.recommendation_rate.rate == 25.0

    # Share of voice: biz=2, Apollo=3, Yashoda=2 => total=7 => 2/7 = 28.57%
    assert report.overall.competitor_share_of_voice.numerator == 2
    assert report.overall.competitor_share_of_voice.denominator == 7
    assert report.overall.competitor_share_of_voice.rate == 28.57

    # Separate platform metrics preserved
    assert report.by_platform["openai"].brand_mention_rate.rate == 50.0
    assert report.by_platform["openai"].website_citation_rate.rate == 50.0
    assert report.by_platform["gemini"].website_citation_rate.denominator == 1
    assert report.by_platform["gemini"].website_citation_rate.rate == 0.0

    # Q2 is a competitor gap question (business absent across both platforms, competitors present)
    assert len(report.competitor_gap_questions) == 1
    assert report.competitor_gap_questions[0]["prompt_text"] == "Q2"
