"""Citation extraction, domain normalization, subdomain matching, deduplication, and classification."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, urlunparse

from integrations.base_provider import CitationItem


@dataclass
class CompetitorDomain:
    competitor_id: Optional[int]
    name: str
    website_url: str


@dataclass
class AnalyzedCitation:
    original_url: str
    normalized_url: str
    normalized_domain: str
    page_title: str
    classification: str  # "customer" | "competitor" | "external"
    matched_competitor_id: Optional[int] = None
    source_type: str = "url_citation"
    snippet: str = ""
    is_duplicate_in_response: bool = False
    is_explicit_citation: bool = True
    has_supporting_segment: bool = False
    chunk_index: Optional[int] = None


def normalize_domain(url_or_host: str) -> str:
    """Extract lowercase registrable/host domain without scheme, port, path, or leading www."""
    raw = (url_or_host or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def normalize_url_for_dedup(url: str) -> str:
    """Normalize URL for duplicate comparison while preserving meaningful path."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    host = normalize_domain(raw)
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((scheme, host, path, "", parsed.query, ""))


def domain_matches(citation_domain: str, target_domain: str) -> bool:
    """Return True on exact match or subdomain match (e.g., blog.brand.in matches brand.in)."""
    c_dom = normalize_domain(citation_domain)
    t_dom = normalize_domain(target_domain)
    if not c_dom or not t_dom:
        return False
    return c_dom == t_dom or c_dom.endswith("." + t_dom)


def analyze_citations(
    citation_items: list[CitationItem],
    customer_website_url: str,
    competitors: Optional[list[CompetitorDomain]] = None,
) -> list[AnalyzedCitation]:
    """Normalize, deduplicate, and classify official provider citations or retrieved sources.

    Deduplication is scoped within `(is_explicit_citation, normalized_url)` so an explicit
    answer citation and a retrieved-only source record do not mask each other.
    """
    customer_domain = normalize_domain(customer_website_url)
    comp_domains = [
        (c.competitor_id, normalize_domain(c.website_url))
        for c in (competitors or [])
        if c.website_url and normalize_domain(c.website_url)
    ]

    analyzed: list[AnalyzedCitation] = []
    seen_keys: set[tuple[bool, str]] = set()

    for item in citation_items or []:
        orig_url = (item.url or "").strip()
        if not orig_url:
            continue
        norm_domain = normalize_domain(orig_url)
        if not norm_domain:
            continue
        norm_url = normalize_url_for_dedup(orig_url)
        is_explicit = bool(getattr(item, "is_explicit_citation", True))
        dedup_key = (is_explicit, norm_url)
        is_dup = dedup_key in seen_keys
        seen_keys.add(dedup_key)

        classification = "external"
        matched_comp_id: Optional[int] = None

        if customer_domain and domain_matches(norm_domain, customer_domain):
            classification = "customer"
        else:
            for comp_id, comp_dom in comp_domains:
                if domain_matches(norm_domain, comp_dom):
                    classification = "competitor"
                    matched_comp_id = comp_id
                    break

        analyzed.append(
            AnalyzedCitation(
                original_url=orig_url,
                normalized_url=norm_url,
                normalized_domain=norm_domain,
                page_title=(item.title or "").strip()[:500],
                classification=classification,
                matched_competitor_id=matched_comp_id,
                source_type=item.source_type or "url_citation",
                snippet=(item.snippet or "").strip()[:500],
                is_duplicate_in_response=is_dup,
                is_explicit_citation=is_explicit,
                has_supporting_segment=bool(getattr(item, "has_supporting_segment", False)),
                chunk_index=getattr(item, "chunk_index", None),
            )
        )

    return analyzed
