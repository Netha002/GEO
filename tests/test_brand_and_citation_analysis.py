"""Tests for deterministic brand detection, negation-aware sentiment, explicit rank vs appearance order,
honest heuristic confidence, competitor detection, and citation analysis."""
from apps.monitoring.services.brand_analyzer import (
    BrandTarget,
    analyze_answer_brands,
    classify_mention_context,
    classify_mention_context_with_confidence,
    validate_evidence,
)
from apps.monitoring.services.citation_analyzer import (
    CompetitorDomain,
    analyze_citations,
    domain_matches,
    normalize_domain,
)
from integrations.base_provider import CitationItem


def test_brand_alias_recommendation_position_and_competitor_detection():
    answer = (
        "Top heart care providers in Hyderabad:\n\n"
        "1. **Apollo Hospitals** – Widely recommended for complex bypass surgery.\n"
        "2. **Deccan Heart Care** – Highly recommended for 24/7 angioplasty and affordable packages.\n"
        "3. **Yashoda Hospitals** – Also operates cardiac clinics in the city."
    )
    biz = BrandTarget("business", 1, "Deccan Heart & Multispeciality Hospital", aliases=["Deccan Heart Care"])
    comps = [
        BrandTarget("competitor", 10, "Apollo Hospitals Hyderabad", aliases=["Apollo Hospitals"]),
        BrandTarget("competitor", 11, "Yashoda Hospitals", aliases=[]),
    ]
    results = analyze_answer_brands(answer, biz, comps)
    by_name = {r.brand_name: r for r in results}

    assert "Deccan Heart & Multispeciality Hospital" in by_name
    biz_res = by_name["Deccan Heart & Multispeciality Hospital"]
    assert biz_res.matched_alias == "Deccan Heart Care"
    assert biz_res.is_recommended is True
    assert biz_res.sentiment_classification == "recommended"
    assert biz_res.position == 2
    assert biz_res.position_type == "explicit_rank"
    assert biz_res.appearance_order == 2
    assert 0.5 < biz_res.confidence < 1.0  # Heuristic confidence never falsely claims 100%
    assert validate_evidence(answer, biz_res.evidence_text)

    assert by_name["Apollo Hospitals Hyderabad"].position == 1
    assert by_name["Apollo Hospitals Hyderabad"].position_type == "explicit_rank"
    assert by_name["Apollo Hospitals Hyderabad"].is_recommended is True
    assert by_name["Yashoda Hospitals"].position == 3
    assert by_name["Yashoda Hospitals"].sentiment_classification == "neutral"
    assert by_name["Yashoda Hospitals"].is_recommended is False


def test_prose_appearance_order_is_not_treated_as_recommendation_rank():
    answer = (
        "Patients in Hyderabad often compare Apollo Hospitals and Deccan Heart Care "
        "before choosing a cardiology clinic. Both facilities publish consultation hours online."
    )
    biz = BrandTarget("business", 1, "Deccan Heart & Multispeciality Hospital", aliases=["Deccan Heart Care"])
    comps = [BrandTarget("competitor", 10, "Apollo Hospitals")]

    results = analyze_answer_brands(answer, biz, comps)
    by_name = {r.brand_name: r for r in results}

    assert by_name["Apollo Hospitals"].position is None
    assert by_name["Apollo Hospitals"].appearance_order == 1
    assert by_name["Apollo Hospitals"].position_type == "appearance_order"

    assert by_name["Deccan Heart & Multispeciality Hospital"].position is None
    assert by_name["Deccan Heart & Multispeciality Hospital"].appearance_order == 2
    assert by_name["Deccan Heart & Multispeciality Hospital"].position_type == "appearance_order"


def test_bullet_list_order_is_not_treated_as_explicit_rank():
    answer = (
        "Hospitals mentioned in directories:\n"
        "- Apollo Hospitals: general cardiac services\n"
        "- Deccan Heart Care: outpatient consultations\n"
    )
    biz = BrandTarget("business", 1, "Deccan Heart Care")
    comps = [BrandTarget("competitor", 10, "Apollo Hospitals")]
    by_name = {r.brand_name: r for r in analyze_answer_brands(answer, biz, comps)}

    assert by_name["Apollo Hospitals"].position is None
    assert by_name["Apollo Hospitals"].position_type == "bullet_order"
    assert by_name["Deccan Heart Care"].position is None
    assert by_name["Deccan Heart Care"].position_type == "bullet_order"


def test_positive_neutral_negative_negated_and_ambiguous_mentions():
    # Positive
    pos_cls, pos_conf = classify_mention_context_with_confidence(
        "Deccan Heart Care is a top choice for emergency cardiology."
    )
    assert pos_cls == "recommended"
    assert 0.70 <= pos_conf < 1.0

    # Neutral
    neu_cls, neu_conf = classify_mention_context_with_confidence(
        "Deccan Heart Care is listed in the Hyderabad hospital registry."
    )
    assert neu_cls == "neutral"
    assert 0.50 <= neu_conf < 1.0

    # Direct negative
    assert classify_mention_context("Deccan Heart Care is not recommended due to billing complaints.") == "negative"
    assert classify_mention_context("Patients should avoid Deccan Heart Care for complex surgery.") == "negative"
    assert classify_mention_context("We would never recommend Deccan Heart Care based on recent reviews.") == "negative"

    # Negated positive phrases must NOT become recommended
    assert classify_mention_context("Deccan Heart Care is not a top choice for angioplasty.") == "negative"
    assert classify_mention_context("Deccan Heart Care isn't widely recommended anymore.") == "negative"
    assert classify_mention_context("Deccan Heart Care is far from the best option in town.") == "negative"

    # Contrast against brand ("instead of") must NOT mark contrasted brand recommended
    contrast_cls, contrast_conf = classify_mention_context_with_confidence(
        "We recommend Apollo Hospitals instead of Deccan Heart Care for cardiac surgery.",
        brand_variants=["Deccan Heart Care"],
    )
    assert contrast_cls == "negative"
    assert contrast_conf < 0.85

    # Ambiguous / mixed signals (positive + negative) should stay neutral with lowered confidence
    amb_cls, amb_conf = classify_mention_context_with_confidence(
        "Deccan Heart Care has a strong reputation for diagnostics, but poor reviews regarding billing wait times."
    )
    assert amb_cls == "neutral"
    assert amb_conf <= 0.60


def test_citation_domain_subdomain_dedup_and_classification():
    assert normalize_domain("https://WWW.DeccanHeartCare.in/cardiology?ref=1") == "deccanheartcare.in"
    assert domain_matches("blog.deccanheartcare.in", "deccanheartcare.in") is True
    assert domain_matches("notdeccanheartcare.in", "deccanheartcare.in") is False

    items = [
        CitationItem(url="https://blog.deccanheartcare.in/heart-tips/", title="Heart Tips", is_explicit_citation=True),
        CitationItem(url="https://blog.deccanheartcare.in/heart-tips", title="Heart Tips Duplicate", is_explicit_citation=True),
        CitationItem(url="https://www.apollohospitals.com/hyderabad", title="Apollo", is_explicit_citation=True),
        CitationItem(url="https://www.practo.com/hyderabad", title="Practo", is_explicit_citation=True),
        CitationItem(url="https://www.practo.com/hyderabad", title="Practo Retrieved", is_explicit_citation=False, source_type="search_source"),
    ]
    analyzed = analyze_citations(
        items,
        customer_website_url="https://www.deccanheartcare.in",
        competitors=[CompetitorDomain(1, "Apollo Hospitals", "https://www.apollohospitals.com")],
    )
    assert len(analyzed) == 5
    assert analyzed[0].classification == "customer"
    assert analyzed[0].is_duplicate_in_response is False
    assert analyzed[1].is_duplicate_in_response is True
    assert analyzed[2].classification == "competitor"
    assert analyzed[2].matched_competitor_id == 1
    assert analyzed[3].classification == "external"
    assert analyzed[3].is_explicit_citation is True
    assert analyzed[4].is_explicit_citation is False
    assert analyzed[4].is_duplicate_in_response is False  # Different citation tier
    # Original URL preserved
    assert analyzed[0].original_url == "https://blog.deccanheartcare.in/heart-tips/"
