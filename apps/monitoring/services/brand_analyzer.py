"""Deterministic brand detection, recommendation classification, competitor detection,
explicit ranking vs appearance-order separation, negation-aware sentiment analysis,
and validated text evidence extraction."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


POSITIVE_RECOMMENDATION_PATTERNS = [
    r"\bhighly\s+recommend(?:ed)?\b",
    r"\bstrongly\s+recommend(?:ed)?\b",
    r"\brecommended\s+for\b",
    r"\brecommended\s+choice\b",
    r"\bwe\s+recommend\b",
    r"\btop\s+(?:choice|pick|option|recommendation|hospital|provider|clinic|agency)\b",
    r"\bbest\s+(?:choice|option|known\s+for|for)\b",
    r"\bstandout\b",
    r"\bwidely\s+(?:recommended|regarded|trusted|recognized|recognised)\b",
    r"\bleading\s+(?:choice|provider|centre|center|hospital|clinic|option)\b",
    r"\bexcellent\s+(?:reputation|choice|care|option|track\s+record)\b",
    r"\bideal\s+(?:for|choice|option)\b",
    r"\bgo-to\b",
    r"\bgreat\s+(?:option|choice)\b",
    r"\btrusted\s+(?:for|name|choice|provider)\b",
    r"\bstrong\s+reputation\b",
    r"\bpopular\s+choice\b",
]

NEGATIVE_SENTIMENT_PATTERNS = [
    r"\bnot\s+(?:widely\s+|highly\s+|strongly\s+)?recommend(?:ed)?\b",
    r"\bdo\s+not\s+recommend\b",
    r"\bdon['’]t\s+recommend\b",
    r"\bdoes\s+not\s+recommend\b",
    r"\bdoesn['’]t\s+recommend\b",
    r"\bnever\s+recommend(?:ed)?\b",
    r"\bno\s+longer\s+recommend(?:ed)?\b",
    r"\bcannot\s+recommend\b",
    r"\bcan['’]t\s+recommend\b",
    r"\bwould\s+not\s+recommend\b",
    r"\bwouldn['’]t\s+recommend\b",
    r"\bwon['’]t\s+recommend\b",
    r"\bhard\s+to\s+recommend\b",
    r"\bnot\s+(?:the\s+)?(?:best|ideal|top|leading|a\s+good|a\s+great|a\s+recommended|worth|trusted|reliable)\b",
    r"\bfar\s+from\s+(?:the\s+)?(?:best|ideal|top)\b",
    r"\bnot\s+known\s+for\b",
    r"\bavoid\b",
    r"\bsteer\s+clear\b",
    r"\bpoor\s+(?:reviews|reputation|service|care|quality|ratings?|outcomes?)\b",
    r"\bpoorly\s+rated\b",
    r"\blow\s+ratings?\b",
    r"\blow-rated\b",
    r"\bnegative\s+(?:reviews|feedback|reputation|experiences?)\b",
    r"\bbad\s+(?:reviews|reputation|service|care|experience)\b",
    r"\bmixed\s+reviews\b",
    r"\bcomplaints?\s+(?:about|regarding|against)\b",
    r"\boverpriced\b",
    r"\bsubpar\b",
    r"\bunreliable\b",
    r"\buntrusted\b",
    r"\bcontroversy\b",
    r"\blawsuit\b",
    r"\bscam\b",
    r"\bfraud\b",
    r"\bcaution\b",
    r"\bwarning\b",
    r"\bcriticized\b",
    r"\bcriticised\b",
    r"\bdisappointing\b",
    r"\bworst\b",
]

# Short-window negation cues checked immediately before positive phrases within the same clause.
_CLAUSE_NEGATION_RE = re.compile(
    r"\b(?:not|never|no\s+longer|hardly|barely|neither|nor|without|lack(?:s|ing)?|"
    r"don['’]t|doesn['’]t|didn['’]t|cannot|can['’]t|won['’]t|wouldn['’]t|"
    r"isn['’]t|aren['’]t|wasn['’]t|weren['’]t|far\s+from|hard\s+to|unlikely\s+to)\b",
    re.IGNORECASE,
)

# Hedging / uncertainty markers lower heuristic confidence.
_HEDGE_RE = re.compile(
    r"\b(?:however|although|though|despite|mixed|some\s+(?:users|patients|customers|reviews)|"
    r"may\s+not|might\s+not|depends\s+on|varies|limited\s+information|unclear|allegedly)\b",
    re.IGNORECASE,
)

# Contrast patterns indicating the brand is contrasted AGAINST a recommendation (e.g. "instead of X").
_CONTRAST_BEFORE_BRAND_TEMPLATE = r"\b(?:instead\s+of|rather\s+than|unlike|over|compared\s+to\s+(?:the\s+weaker\s+)?|avoid(?:ing)?|not)\s+(?:\*\*)?{brand}(?:\*\*)?"

_POS_REGEXES = [re.compile(p, re.IGNORECASE) for p in POSITIVE_RECOMMENDATION_PATTERNS]
_NEG_REGEXES = [re.compile(p, re.IGNORECASE) for p in NEGATIVE_SENTIMENT_PATTERNS]

_NUMBERED_LINE_RE = re.compile(r"^\s*(?:\*\*)?(\d{1,2})[.)]\s+(.*)$")
_BULLET_LINE_RE = re.compile(r"^\s*[-*•]\s+(.*)$")


@dataclass
class BrandTarget:
    entity_type: str  # "business" | "competitor"
    entity_id: Optional[int]
    canonical_name: str
    aliases: list[str] = field(default_factory=list)

    def all_variants(self) -> list[str]:
        """Return deduplicated candidate brand strings sorted longest-first for accurate matching."""
        raw_names = [self.canonical_name] + list(self.aliases or [])
        variants: list[str] = []
        seen: set[str] = set()
        for name in raw_names:
            cleaned = (name or "").strip()
            if len(cleaned) < 2:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                variants.append(cleaned)
            # Also add ampersand/and variation
            if "&" in cleaned:
                alt = re.sub(r"\s*&\s*", " and ", cleaned)
                if alt.lower() not in seen:
                    seen.add(alt.lower())
                    variants.append(alt)
            elif " and " in cleaned.lower():
                alt = re.sub(r"\s+and\s+", " & ", cleaned, flags=re.IGNORECASE)
                if alt.lower() not in seen:
                    seen.add(alt.lower())
                    variants.append(alt)
        variants.sort(key=len, reverse=True)
        return variants


@dataclass
class BrandDetectionResult:
    entity_type: str  # "business" | "competitor"
    entity_id: Optional[int]
    brand_name: str
    matched_alias: str
    is_mentioned: bool
    sentiment_classification: str  # "recommended" | "neutral" | "negative"
    is_recommended: bool
    position: Optional[int]  # Explicit numbered ranking ONLY (None for bullets/prose)
    evidence_text: str
    match_count: int
    confidence: float = 0.70  # Honest heuristic confidence (< 1.0)
    appearance_order: Optional[int] = None
    position_type: str = "none"  # explicit_rank | bullet_order | appearance_order | none


def _compile_brand_pattern(term: str) -> re.Pattern:
    escaped = re.escape(term)
    # Match flexible whitespace between words and enforce non-alphanumeric boundaries
    escaped = re.sub(r"\\\s+", lambda _: r"\s+", escaped)
    return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)


def _extract_context_window(answer_text: str, start: int, end: int) -> str:
    """Extract the exact line or sentence surrounding a match, guaranteed to be a substring of answer_text."""
    line_start = answer_text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = answer_text.find("\n", end)
    line_end = len(answer_text) if line_end == -1 else line_end
    line = answer_text[line_start:line_end].strip()

    if len(line) <= 420:
        return line

    sent_start = max(
        answer_text.rfind(". ", line_start, start),
        answer_text.rfind("! ", line_start, start),
        answer_text.rfind("? ", line_start, start),
    )
    sent_start = line_start if sent_start == -1 else sent_start + 2
    next_breaks = [
        pos for pos in (
            answer_text.find(". ", end, line_end),
            answer_text.find("! ", end, line_end),
            answer_text.find("? ", end, line_end),
        )
        if pos != -1
    ]
    sent_end = min(next_breaks) + 1 if next_breaks else line_end
    snippet = answer_text[sent_start:sent_end].strip()
    return snippet[:450]


def _detect_explicit_position(answer_text: str, patterns: list[re.Pattern]) -> tuple[Optional[int], str]:
    """Identify explicit numbered-list rank separately from unranked bullet list order.

    Returns:
        `(explicit_rank, position_type)` where `explicit_rank` is ONLY populated for
        explicit numbered list items (`1. Brand`, `2. Brand`), never for bullets or prose.
    """
    lines = answer_text.splitlines()
    for line in lines:
        num_match = _NUMBERED_LINE_RE.match(line)
        if num_match:
            rank = int(num_match.group(1))
            body = num_match.group(2)
            if any(p.search(body) for p in patterns):
                return rank, "explicit_rank"
            continue
        bul_match = _BULLET_LINE_RE.match(line)
        if bul_match:
            body = bul_match.group(1)
            if any(p.search(body) for p in patterns):
                return None, "bullet_order"
    return None, "none"


def _is_positive_match_negated(text: str, match_start: int) -> bool:
    """Return True if a negation cue appears shortly before a positive phrase in the same clause."""
    window_start = max(0, match_start - 48)
    prefix = text[window_start:match_start]
    # Stop at the nearest clause boundary so earlier contrast clauses don't falsely negate.
    clause_parts = re.split(r"[.;:!?—–]|\b(?:but|however|although|though|yet)\b|,", prefix, flags=re.IGNORECASE)
    local_prefix = clause_parts[-1] if clause_parts else prefix
    # Limit to last ~6 words of the local clause
    words = local_prefix.split()
    scoped = " ".join(words[-6:])
    return bool(_CLAUSE_NEGATION_RE.search(scoped))


def _brand_is_contrasted_negatively(evidence_text: str, brand_variants: list[str]) -> bool:
    """Detect patterns like 'recommend Apollo instead of <Brand>'."""
    for variant in brand_variants:
        escaped = re.escape(variant)
        escaped = re.sub(r"\\\s+", lambda _: r"\s+", escaped)
        pattern = re.compile(_CONTRAST_BEFORE_BRAND_TEMPLATE.format(brand=escaped), re.IGNORECASE)
        if pattern.search(evidence_text):
            return True
    return False


def classify_mention_context_with_confidence(
    evidence_text: str,
    *,
    brand_variants: Optional[list[str]] = None,
    is_canonical_match: bool = True,
    alias_length: int = 10,
) -> tuple[str, float]:
    """Classify a mention snippet as negative, recommended, or neutral with an honest heuristic confidence.

    Rules:
    - Never claims 1.0 confidence for heuristic detection (capped at 0.92).
    - Negative patterns run before positive patterns.
    - Every positive phrase match is checked for local clause negation so negated
      positives (e.g. "is not a top choice", "would never recommend") are NOT marked positive.
    - Conflicting positive + negative signals or heavy hedging lower confidence.
    """
    if not evidence_text or not evidence_text.strip():
        return "neutral", 0.45

    has_negative_pattern = any(r.search(evidence_text) for r in _NEG_REGEXES)
    has_contrast_against = bool(
        brand_variants and _brand_is_contrasted_negatively(evidence_text, brand_variants)
    )

    unnegated_pos = False
    negated_pos = False
    for r in _POS_REGEXES:
        for m in r.finditer(evidence_text):
            if _is_positive_match_negated(evidence_text, m.start()):
                negated_pos = True
            else:
                unnegated_pos = True

    has_hedge = bool(_HEDGE_RE.search(evidence_text))

    # Ambiguous penalty if matched via a very short alias/acronym or non-canonical alias
    match_quality_adj = 0.0
    if not is_canonical_match:
        match_quality_adj -= 0.05
    if alias_length <= 4:
        match_quality_adj -= 0.12

    if has_negative_pattern or has_contrast_against or (negated_pos and not unnegated_pos):
        if unnegated_pos:
            # Mixed / conflicting positive and negative cues in the same snippet
            if has_contrast_against:
                return "negative", round(max(0.35, min(0.75, 0.65 + match_quality_adj)), 2)
            return "neutral", round(max(0.35, min(0.60, 0.48 + match_quality_adj)), 2)
        base = 0.86 if not has_hedge else 0.68
        return "negative", round(max(0.35, min(0.92, base + match_quality_adj)), 2)

    if unnegated_pos:
        base = 0.84 if not has_hedge else 0.62
        return "recommended", round(max(0.35, min(0.90, base + match_quality_adj)), 2)

    # Neutral plain mention (no clear recommendation or negative cues)
    base = 0.72 if not has_hedge else 0.55
    return "neutral", round(max(0.35, min(0.80, base + match_quality_adj)), 2)


def classify_mention_context(evidence_text: str) -> str:
    """Backward-compatible wrapper returning negative, recommended, or neutral."""
    sentiment, _ = classify_mention_context_with_confidence(evidence_text)
    return sentiment


def validate_evidence(answer_text: str, evidence_text: str) -> bool:
    """Ensure stored evidence genuinely appears in the original AI response."""
    if not evidence_text or not answer_text:
        return False
    return evidence_text in answer_text


def analyze_answer_brands(
    answer_text: str,
    business_target: BrandTarget,
    competitor_targets: Optional[list[BrandTarget]] = None,
) -> list[BrandDetectionResult]:
    """Detect mentions, sentiment/recommendations, explicit rank vs appearance order, and validated evidence."""
    if not answer_text or not answer_text.strip():
        return []

    all_targets = [business_target] + list(competitor_targets or [])
    results: list[BrandDetectionResult] = []
    first_offsets: dict[tuple[str, Optional[int], str], int] = {}

    for target in all_targets:
        variants = target.all_variants()
        if not variants:
            continue
        compiled = [(v, _compile_brand_pattern(v)) for v in variants]

        all_matches: list[tuple[int, int, str]] = []
        for variant_text, pattern in compiled:
            for m in pattern.finditer(answer_text):
                all_matches.append((m.start(), m.end(), variant_text))

        if not all_matches:
            continue

        # Sort by appearance order and deduplicate overlapping spans
        all_matches.sort(key=lambda x: (x[0], -(x[1] - x[0])))
        deduped_matches: list[tuple[int, int, str]] = []
        last_end = -1
        for start, end, alias in all_matches:
            if start >= last_end:
                deduped_matches.append((start, end, alias))
                last_end = end

        first_start, first_end, primary_alias = deduped_matches[0]
        first_offsets[(target.entity_type, target.entity_id, target.canonical_name)] = first_start
        is_canonical = primary_alias.strip().lower() == target.canonical_name.strip().lower()

        best_classification = "neutral"
        best_confidence = 0.72 if is_canonical else 0.67
        best_evidence = _extract_context_window(answer_text, first_start, first_end)
        if not validate_evidence(answer_text, best_evidence):
            best_evidence = answer_text[max(0, first_start - 60):min(len(answer_text), first_end + 120)]

        # Evaluate every mention's context; prioritize negative > recommended > neutral
        seen_positive = False
        for start, end, matched_alias in deduped_matches:
            snippet = _extract_context_window(answer_text, start, end)
            if not validate_evidence(answer_text, snippet):
                snippet = answer_text[max(0, start - 60):min(len(answer_text), end + 120)]
            alias_is_canon = matched_alias.strip().lower() == target.canonical_name.strip().lower()
            cls, conf = classify_mention_context_with_confidence(
                snippet,
                brand_variants=variants,
                is_canonical_match=alias_is_canon,
                alias_length=len(matched_alias.strip()),
            )
            if cls == "negative":
                best_classification = "negative"
                best_confidence = conf if not seen_positive else round(min(conf, 0.60), 2)
                best_evidence = snippet
                break
            if cls == "recommended" and best_classification != "recommended":
                seen_positive = True
                best_classification = "recommended"
                best_confidence = conf
                best_evidence = snippet
            elif cls == "neutral" and best_classification == "neutral":
                best_confidence = min(best_confidence, conf)

        explicit_rank, pos_type = _detect_explicit_position(answer_text, [p for _, p in compiled])

        results.append(
            BrandDetectionResult(
                entity_type=target.entity_type,
                entity_id=target.entity_id,
                brand_name=target.canonical_name,
                matched_alias=primary_alias,
                is_mentioned=True,
                sentiment_classification=best_classification,
                is_recommended=(best_classification == "recommended"),
                position=explicit_rank,  # None unless explicit numbered list rank!
                evidence_text=best_evidence,
                match_count=len(deduped_matches),
                confidence=round(min(0.95, max(0.25, best_confidence)), 2),
                appearance_order=None,
                position_type=pos_type,
            )
        )

    # Always compute separate appearance_order (1-based first appearance across matched brands)
    if results:
        ordered = sorted(
            results,
            key=lambda r: first_offsets.get((r.entity_type, r.entity_id, r.brand_name), 10**9),
        )
        for idx, res in enumerate(ordered, start=1):
            res.appearance_order = idx
            if res.position is None and res.position_type == "none" and len(results) > 1:
                res.position_type = "appearance_order"

    return results
