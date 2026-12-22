"""Pure-Python inline SVG chart generators for WeasyPrint monthly PDF reports.

WeasyPrint renders static HTML/CSS/SVG (without executing JavaScript), so
historical trend charts and platform comparison charts are rendered as crisp
vector SVGs directly from database metrics.
"""
from __future__ import annotations

from html import escape
from typing import Optional


def build_trend_line_svg(
    labels: list[str],
    series: list[dict],
    *,
    title: str = "Historical AI Visibility Trend (%)",
    width: int = 680,
    height: int = 240,
) -> str:
    """Render a multi-series 0-100% trend line chart as an inline SVG string.

    Each item in `series` has: {"name": str, "color": str, "values": list[Optional[float]]}
    """
    if not labels or not series:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="90">'
            f'<rect width="100%" height="100%" fill="#f8fafc" rx="6"/>'
            f'<text x="{width // 2}" y="50" text-anchor="middle" fill="#64748b" font-size="12" font-family="DejaVu Sans, sans-serif">'
            f'Insufficient historical snapshots to plot trend chart.</text></svg>'
        )

    pad_left, pad_right, pad_top, pad_bottom = 48, 20, 34, 48
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    n = len(labels)

    def x_pos(i: int) -> float:
        if n == 1:
            return pad_left + plot_w / 2.0
        return pad_left + (i / (n - 1)) * plot_w

    def y_pos(val: float) -> float:
        clamped = max(0.0, min(100.0, float(val)))
        return pad_top + plot_h * (1.0 - clamped / 100.0)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" style="font-family: DejaVu Sans, Arial, sans-serif;">',
        f'<rect width="{width}" height="{height}" fill="#ffffff" stroke="#e2e8f0" rx="6"/>',
        f'<text x="{pad_left}" y="20" font-size="12" font-weight="bold" fill="#0f172a">{escape(title)}</text>',
    ]

    # Grid lines & Y-axis labels (0, 25, 50, 75, 100)
    for tick in (0, 25, 50, 75, 100):
        y = y_pos(tick)
        parts.append(f'<line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{pad_left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{tick}%</text>')

    # X-axis labels
    for i, lbl in enumerate(labels):
        x = x_pos(i)
        parts.append(f'<text x="{x:.1f}" y="{height - 26}" text-anchor="middle" font-size="9.5" fill="#475569">{escape(lbl)}</text>')

    # Series lines + markers
    for s in series:
        color = s.get("color", "#2563eb")
        vals = s.get("values") or []
        coords = [(x_pos(i), y_pos(v)) for i, v in enumerate(vals) if v is not None]
        if len(coords) >= 2:
            points = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.4" points="{points}"/>')
        for x, y in coords:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{color}" stroke="#ffffff" stroke-width="1.2"/>')

    # Legend at bottom
    lx = pad_left
    ly = height - 8
    for s in series:
        color = s.get("color", "#2563eb")
        name = escape(s.get("name", ""))
        parts.append(f'<rect x="{lx}" y="{ly - 8}" width="10" height="8" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{lx + 14}" y="{ly}" font-size="10" fill="#334155">{name}</text>')
        lx += max(110, len(name) * 6 + 32)

    parts.append("</svg>")
    return "".join(parts)


def build_platform_comparison_svg(
    openai_metrics: dict[str, Optional[float]],
    gemini_metrics: dict[str, Optional[float]],
    *,
    width: int = 680,
    height: int = 210,
) -> str:
    """Grouped bar chart comparing OpenAI vs Gemini across key visibility rates."""
    categories = [
        ("Mention Rate", "brand_mention_rate"),
        ("Citation Rate", "website_citation_rate"),
        ("Recommendation", "recommendation_rate"),
        ("Share of Voice", "competitor_share_of_voice"),
    ]
    pad_left, pad_right, pad_top, pad_bottom = 48, 20, 34, 44
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    group_w = plot_w / len(categories)
    bar_w = min(36, group_w * 0.28)

    def y_pos(val: float) -> float:
        return pad_top + plot_h * (1.0 - max(0.0, min(100.0, val)) / 100.0)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" style="font-family: DejaVu Sans, Arial, sans-serif;">',
        f'<rect width="{width}" height="{height}" fill="#ffffff" stroke="#e2e8f0" rx="6"/>',
        f'<text x="{pad_left}" y="20" font-size="12" font-weight="bold" fill="#0f172a">Platform Comparison: OpenAI vs Gemini (%)</text>',
    ]

    for tick in (0, 25, 50, 75, 100):
        y = y_pos(tick)
        parts.append(f'<line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{pad_left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#64748b">{tick}%</text>')

    for idx, (label, key) in enumerate(categories):
        cx = pad_left + idx * group_w + group_w / 2.0
        oa_val = openai_metrics.get(key)
        gm_val = gemini_metrics.get(key)

        for offset, val, color in ((-bar_w - 3, oa_val, "#10a37f"), (3, gm_val, "#2563eb")):
            v = float(val) if val is not None else 0.0
            y = y_pos(v)
            h = max(0.0, pad_top + plot_h - y)
            bx = cx + offset
            parts.append(f'<rect x="{bx:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{h:.1f}" fill="{color}" rx="3"/>')
            txt = f"{v:.0f}%" if val is not None else "N/A"
            parts.append(f'<text x="{bx + bar_w / 2:.1f}" y="{max(pad_top + 10, y - 4):.1f}" text-anchor="middle" font-size="9" fill="#334155">{txt}</text>')

        parts.append(f'<text x="{cx:.1f}" y="{height - 24}" text-anchor="middle" font-size="10" fill="#334155">{escape(label)}</text>')

    # Legend
    parts.append(f'<rect x="{pad_left}" y="{height - 14}" width="10" height="8" rx="2" fill="#10a37f"/>')
    parts.append(f'<text x="{pad_left + 14}" y="{height - 6}" font-size="10" fill="#334155">OpenAI (Web Search)</text>')
    parts.append(f'<rect x="{pad_left + 160}" y="{height - 14}" width="10" height="8" rx="2" fill="#2563eb"/>')
    parts.append(f'<text x="{pad_left + 174}" y="{height - 6}" font-size="10" fill="#334155">Gemini (Google Grounding)</text>')
    parts.append("</svg>")
    return "".join(parts)
