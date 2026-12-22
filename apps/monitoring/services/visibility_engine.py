"""Versioned AI Visibility Calculation Engine.

Enforces strict statistical rules:
- Failed API requests are excluded from valid-response denominators.
- Each brand is counted at most once per response for response-level metrics.
- Mentions, recommendations, and domain citations are strictly separated.
- OpenAI and Gemini metrics are always tracked separately as well as overall.
- Denominators are explicitly stored for every computed metric; missing data yields None (never invented).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, asdict
from typing import Optional

METHODOLOGY_VERSION = "1.1.0"

CITATION_DEFINITION = (
    "Website Citation Rate counts explicit answer citations only: OpenAI url_citation "
    "annotations and Gemini grounding chunks backed by grounding_supports segments. "
    "Consulted/retrieved-only search sources are stored separately and excluded from "
    "answer citation counts and Website Citation Rate."
)


@dataclass
class ExecutionRecord:
    """Framework-agnostic record representing one (question x platform) execution."""
    execution_id: int
    prompt_id: int
    prompt_text: str
    platform: str  # "openai" | "gemini" | ...
    status: str  # "success" | "failed" | "rate_limited" | "timeout"
    search_executed: bool = False
    business_mentioned: bool = False
    business_recommended: bool = False
    business_sentiment: str = ""  # recommended | neutral | negative | ""
    customer_domain_cited: bool = False
    competitor_mentions: set[str] = field(default_factory=set)
    competitor_recommendations: set[str] = field(default_factory=set)
    cited_urls: list[dict] = field(default_factory=list)  # Explicit answer citations: [{url, domain, title, classification}]
    retrieved_urls: list[dict] = field(default_factory=list)  # Retrieved-only search sources (excluded from citation rate)


@dataclass
class MetricValue:
    rate: Optional[float]  # Percentage 0.0 - 100.0, or None if denominator == 0
    numerator: int
    denominator: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PlatformMetrics:
    platform: str
    total_planned: int
    valid_responses: int
    failed_executions: int
    valid_searchable_responses: int
    execution_success_rate: MetricValue
    brand_mention_rate: MetricValue
    website_citation_rate: MetricValue
    recommendation_rate: MetricValue
    competitor_share_of_voice: MetricValue
    competitor_metrics: dict[str, dict] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "platform": self.platform,
            "total_planned": self.total_planned,
            "valid_responses": self.valid_responses,
            "failed_executions": self.failed_executions,
            "valid_searchable_responses": self.valid_searchable_responses,
            "execution_success_rate": self.execution_success_rate.to_dict(),
            "brand_mention_rate": self.brand_mention_rate.to_dict(),
            "website_citation_rate": self.website_citation_rate.to_dict(),
            "recommendation_rate": self.recommendation_rate.to_dict(),
            "competitor_share_of_voice": self.competitor_share_of_voice.to_dict(),
            "competitor_metrics": self.competitor_metrics,
        }


@dataclass
class VisibilityReport:
    methodology_version: str
    overall: PlatformMetrics
    by_platform: dict[str, PlatformMetrics]
    citation_page_frequency: list[dict]
    citation_breakdown: dict[str, int]
    competitor_gap_questions: list[dict]

    def to_dict(self) -> dict:
        return {
            "methodology_version": self.methodology_version,
            "overall": self.overall.to_dict(),
            "by_platform": {k: v.to_dict() for k, v in self.by_platform.items()},
            "citation_page_frequency": self.citation_page_frequency,
            "citation_breakdown": self.citation_breakdown,
            "competitor_gap_questions": self.competitor_gap_questions,
        }


def _pct(numerator: int, denominator: int) -> MetricValue:
    if denominator <= 0:
        return MetricValue(rate=None, numerator=numerator, denominator=0)
    return MetricValue(
        rate=round((numerator / denominator) * 100.0, 2),
        numerator=numerator,
        denominator=denominator,
    )


def _compute_bucket(
    label: str,
    records: list[ExecutionRecord],
    tracked_competitors: Optional[list[str]] = None,
) -> PlatformMetrics:
    total_planned = len(records)
    valid = [r for r in records if r.status == "success"]
    failed = total_planned - len(valid)
    searchable = [r for r in valid if r.search_executed]

    # Response-level deduplication: each ExecutionRecord counts at most once per brand
    biz_mentions = sum(1 for r in valid if r.business_mentioned)
    biz_recs = sum(1 for r in valid if r.business_recommended)
    cust_cites = sum(1 for r in searchable if r.customer_domain_cited)

    comp_mention_counts: Counter = Counter()
    comp_rec_counts: Counter = Counter()
    for name in tracked_competitors or []:
        comp_mention_counts[name] = 0
        comp_rec_counts[name] = 0

    for r in valid:
        for comp in set(r.competitor_mentions):
            comp_mention_counts[comp] += 1
        for comp in set(r.competitor_recommendations):
            comp_rec_counts[comp] += 1

    total_tracked_brand_mentions = biz_mentions + sum(comp_mention_counts.values())

    comp_metrics: dict[str, dict] = {}
    for comp_name in sorted(comp_mention_counts.keys()):
        m_count = comp_mention_counts[comp_name]
        r_count = comp_rec_counts[comp_name]
        comp_metrics[comp_name] = {
            "mention_rate": _pct(m_count, len(valid)).to_dict(),
            "recommendation_rate": _pct(r_count, len(valid)).to_dict(),
            "share_of_voice": _pct(m_count, total_tracked_brand_mentions).to_dict(),
        }

    return PlatformMetrics(
        platform=label,
        total_planned=total_planned,
        valid_responses=len(valid),
        failed_executions=failed,
        valid_searchable_responses=len(searchable),
        execution_success_rate=_pct(len(valid), total_planned),
        brand_mention_rate=_pct(biz_mentions, len(valid)),
        website_citation_rate=_pct(cust_cites, len(searchable)),
        recommendation_rate=_pct(biz_recs, len(valid)),
        competitor_share_of_voice=_pct(biz_mentions, total_tracked_brand_mentions),
        competitor_metrics=comp_metrics,
    )


def calculate_visibility(
    records: list[ExecutionRecord],
    tracked_competitors: Optional[list[str]] = None,
    methodology_version: str = METHODOLOGY_VERSION,
) -> VisibilityReport:
    """Compute comprehensive visibility metrics overall and per AI platform."""
    overall = _compute_bucket("overall", records, tracked_competitors)

    grouped: dict[str, list[ExecutionRecord]] = defaultdict(list)
    for r in records:
        grouped[r.platform].append(r)

    # Always keep openai & gemini separate if present
    by_platform = {
        plat: _compute_bucket(plat, plat_records, tracked_competitors)
        for plat, plat_records in sorted(grouped.items())
    }

    # Citation page frequency & breakdown across valid responses only
    url_counter: Counter = Counter()
    url_meta: dict[str, dict] = {}
    breakdown = {"customer": 0, "competitor": 0, "external": 0}

    for r in records:
        if r.status != "success":
            continue
        seen_in_resp: set[str] = set()
        for c in r.cited_urls:
            url = c.get("url", "")
            if not url or url in seen_in_resp:
                continue
            seen_in_resp.add(url)
            url_counter[url] += 1
            cls = c.get("classification", "external")
            if cls in breakdown:
                breakdown[cls] += 1
            if url not in url_meta:
                url_meta[url] = {
                    "url": url,
                    "domain": c.get("domain", ""),
                    "title": c.get("title", ""),
                    "classification": cls,
                    "platforms": set(),
                }
            url_meta[url]["platforms"].add(r.platform)

    citation_page_frequency = [
        {
            "url": url,
            "domain": url_meta[url]["domain"],
            "title": url_meta[url]["title"],
            "classification": url_meta[url]["classification"],
            "count": count,
            "platforms": sorted(url_meta[url]["platforms"]),
        }
        for url, count in url_counter.most_common(25)
    ]

    # Questions where competitors appear but customer does NOT (valid responses)
    by_prompt: dict[int, list[ExecutionRecord]] = defaultdict(list)
    for r in records:
        if r.status == "success":
            by_prompt[r.prompt_id].append(r)

    gap_questions: list[dict] = []
    for prompt_id, p_records in by_prompt.items():
        biz_appeared = any(r.business_mentioned for r in p_records)
        comps_found = sorted({c for r in p_records for c in r.competitor_mentions})
        if not biz_appeared and comps_found:
            gap_questions.append(
                {
                    "prompt_id": prompt_id,
                    "prompt_text": p_records[0].prompt_text,
                    "competitors": comps_found,
                    "platforms": sorted({r.platform for r in p_records if r.competitor_mentions}),
                }
            )

    return VisibilityReport(
        methodology_version=methodology_version,
        overall=overall,
        by_platform=by_platform,
        citation_page_frequency=citation_page_frequency,
        citation_breakdown=breakdown,
        competitor_gap_questions=gap_questions,
    )
