"""Template filters and safe HTML/URL sanitizers for GEO Intelligence templates."""
from __future__ import annotations

from html import escape
from html.parser import HTMLParser
from urllib.parse import urlparse

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_ALLOWED_TAGS = {"div", "span", "a", "p", "br", "ul", "li"}
_DROP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "svg", "noscript"}
_VOID_TAGS = {"br"}


def _is_safe_http_url(raw_url: str) -> bool:
    if not raw_url:
        return False
    parsed = urlparse(raw_url.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


class _SafeProviderHTMLParser(HTMLParser):
    """Strict allowlist HTML sanitizer for third-party provider HTML fragments (e.g. Gemini suggestions)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._drop_depth = 0
        self._open_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or tag_l not in _ALLOWED_TAGS:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        safe_attrs: list[str] = []

        if "class" in attr_map:
            cleaned_class = " ".join(
                tok for tok in attr_map["class"].split() if tok.replace("-", "").replace("_", "").isalnum()
            )
            if cleaned_class:
                safe_attrs.append(f'class="{escape(cleaned_class, quote=True)}"')

        if "title" in attr_map and attr_map["title"]:
            safe_attrs.append(f'title="{escape(attr_map["title"][:200], quote=True)}"')

        if tag_l == "a":
            href = attr_map.get("href", "").strip()
            if _is_safe_http_url(href):
                safe_attrs.append(f'href="{escape(href, quote=True)}"')
                safe_attrs.append('target="_blank"')
                safe_attrs.append('rel="noopener noreferrer"')
            else:
                # Unsafe URL scheme (e.g. javascript:, data:): downgrade to plain span
                self.parts.append("<span>")
                self._open_stack.append("span")
                return

        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        if tag_l in _VOID_TAGS:
            self.parts.append(f"<{tag_l}{attr_str}>")
        else:
            self.parts.append(f"<{tag_l}{attr_str}>")
            self._open_stack.append(tag_l)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or tag_l in _VOID_TAGS:
            return
        # Close matching tag if present on stack
        if tag_l in self._open_stack:
            while self._open_stack:
                top = self._open_stack.pop()
                self.parts.append(f"</{top}>")
                if top == tag_l:
                    break
        elif tag_l == "a" and "span" in self._open_stack:
            while self._open_stack:
                top = self._open_stack.pop()
                self.parts.append(f"</{top}>")
                if top == "span":
                    break

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        self.parts.append(escape(data))

    def get_html(self) -> str:
        while self._open_stack:
            self.parts.append(f"</{self._open_stack.pop()}>")
        return "".join(self.parts)


def sanitize_html_fragment(raw_html: str) -> str:
    """Sanitize untrusted provider HTML using a strict allowlist of tags and safe HTTP(S) links."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    parser = _SafeProviderHTMLParser()
    parser.feed(raw_html)
    parser.close()
    return parser.get_html()


@register.filter
def sanitize_provider_html(value):
    return mark_safe(sanitize_html_fragment(value or ""))


@register.filter
def safe_http_url(value):
    raw = str(value or "").strip()
    return raw if _is_safe_http_url(raw) else ""


@register.filter
def fmt_pct(value):
    if value is None or value == "":
        return "N/A"
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "N/A"


@register.filter
def fmt_delta(value):
    if value is None or value == "":
        return ""
    try:
        num = float(value)
        sign = "+" if num > 0 else ""
        return f"{sign}{num:.1f}pp"
    except (TypeError, ValueError):
        return ""


@register.filter
def fmt_confidence(value):
    if value is None or value == "":
        return "N/A"
    try:
        return f"{round(float(value) * 100)}%"
    except (TypeError, ValueError):
        return "N/A"


@register.filter
def get_item(mapping, key):
    if isinstance(mapping, dict):
        return mapping.get(key)
    return None


@register.simple_tag(takes_context=True)
def query_replace(context, **kwargs):
    """Preserve all active GET query parameters while updating specified keys (e.g. page)."""
    request = context.get("request")
    params = request.GET.copy() if request is not None else {}
    for key, val in kwargs.items():
        if val is None or val == "":
            params.pop(key, None)
        else:
            params[key] = str(val)
    return params.urlencode() if hasattr(params, "urlencode") else ""
