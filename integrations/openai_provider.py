"""OpenAI Responses API provider using the hosted web_search tool.

Reference: https://developers.openai.com/api/docs/guides/tools-web-search
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

from config.logging_utils import redact_secrets
from integrations.base_provider import (
    BaseAIProvider,
    CitationItem,
    ExecutionStatus,
    ProviderAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderResult,
    ProviderTimeoutError,
    UsageInfo,
)

logger = logging.getLogger(__name__)


def _to_plain_dict(obj: Any) -> Any:
    """Recursively convert Pydantic / OpenAI SDK objects into JSON-serializable dicts."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {k: _to_plain_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain_dict(item) for item in obj]
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dict__"):
        return {k: _to_plain_dict(v) for k, v in obj.__dict__.items() if not k.startswith("_")}
    return str(obj)


class OpenAIProvider(BaseAIProvider):
    """Reusable OpenAI Responses API client with web_search tool support."""

    platform_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        timeout_seconds: int = 60,
        max_retries: int = 0,
        require_web_search: bool = True,
        base_url: str = "",
    ) -> None:
        """Initialize OpenAI provider.

        `max_retries` defaults to 0 so retry orchestration stays strictly in a single
        layer (Celery task / monitoring orchestrator) without nested retry multiplication.
        `require_web_search` enforces `tool_choice={"type": "web_search"}` on monitoring requests.
        `base_url` is optional and only overrides the SDK endpoint when explicitly set.
        """
        super().__init__(
            api_key=api_key,
            model=model or "gpt-4o-mini",
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        self.require_web_search = require_web_search
        self.base_url = (base_url or "").strip()

    def _build_web_search_tool(self, location_context: Optional[dict[str, str]] = None) -> dict[str, Any]:
        tool: dict[str, Any] = {"type": "web_search"}
        if location_context:
            user_loc: dict[str, str] = {"type": "approximate"}
            country = (location_context.get("country_code") or "").strip().upper()
            if len(country) == 2:
                user_loc["country"] = country
            if location_context.get("city"):
                user_loc["city"] = location_context["city"].strip()
            if location_context.get("state"):
                user_loc["region"] = location_context["state"].strip()
            if len(user_loc) > 1:
                tool["user_location"] = user_loc
        return tool

    @classmethod
    def parse_response(
        cls,
        raw_payload: Any,
        question: str,
        fallback_model: str = "gpt-4o-mini",
        latency_ms: int = 0,
        tool_choice_used: Optional[str] = None,
    ) -> ProviderResult:
        """Normalize an OpenAI Responses API object or raw JSON dict into ProviderResult.

        Strictly separates:
        - `citations`: Explicit final-answer `url_citation` annotations only.
        - `retrieved_sources`: All `web_search_call.action.sources` consulted during search.
        Search-returned sources that are NOT explicitly annotated in the answer are NEVER
        promoted to `citations`.
        """
        raw_dict = _to_plain_dict(raw_payload) if not isinstance(raw_payload, dict) else raw_payload
        if not isinstance(raw_dict, dict):
            raise ProviderError("Malformed OpenAI response: expected a JSON object.")
        model_id = raw_dict.get("model") or fallback_model
        output_items_raw = raw_dict.get("output")
        if output_items_raw is None:
            output_items: list[Any] = []
        elif isinstance(output_items_raw, list):
            output_items = output_items_raw
        else:
            raise ProviderError("Malformed OpenAI response: 'output' must be a list.")

        text_parts: list[str] = []
        citations: list[CitationItem] = []
        seen_citation_keys: set[tuple[str, Optional[int], Optional[int]]] = set()
        search_queries: list[str] = []
        consulted_sources_raw: list[dict[str, Any]] = []
        search_calls = 0

        for item in output_items:
            if not isinstance(item, dict):
                raise ProviderError("Malformed OpenAI response: each output item must be an object.")
            item_type = item.get("type")
            if item_type == "web_search_call":
                search_calls += 1
                action = item.get("action") if isinstance(item.get("action"), dict) else {}
                query = action.get("query")
                if query:
                    search_queries.append(query)
                queries_list = action.get("queries")
                if isinstance(queries_list, list):
                    search_queries.extend(q for q in queries_list if isinstance(q, str))
                raw_sources = action.get("sources")
                if isinstance(raw_sources, list):
                    for src in raw_sources:
                        if isinstance(src, dict) and src.get("url"):
                            consulted_sources_raw.append(src)

            elif item_type == "message":
                content_blocks = item.get("content")
                if content_blocks is None:
                    content_blocks = []
                elif not isinstance(content_blocks, list):
                    raise ProviderError("Malformed OpenAI response: message 'content' must be a list.")
                for content_block in content_blocks:
                    if not isinstance(content_block, dict):
                        continue
                    block_type = content_block.get("type")
                    if block_type in {"output_text", "text"}:
                        block_text = content_block.get("text") or ""
                        if block_text:
                            text_parts.append(block_text)
                        for ann in content_block.get("annotations") or []:
                            if not isinstance(ann, dict):
                                continue
                            if ann.get("type") == "url_citation" and ann.get("url"):
                                url = ann["url"].strip()
                                start_idx = ann.get("start_index")
                                end_idx = ann.get("end_index")
                                key = (url, start_idx, end_idx)
                                if key in seen_citation_keys:
                                    continue
                                seen_citation_keys.add(key)
                                snippet = ""
                                has_segment = False
                                if (
                                    isinstance(start_idx, int)
                                    and isinstance(end_idx, int)
                                    and 0 <= start_idx < end_idx <= len(block_text)
                                ):
                                    snippet = block_text[start_idx:end_idx]
                                    has_segment = True
                                citations.append(
                                    CitationItem(
                                        url=url,
                                        title=(ann.get("title") or "").strip(),
                                        start_index=start_idx,
                                        end_index=end_idx,
                                        snippet=snippet,
                                        source_type="url_citation",
                                        is_explicit_citation=True,
                                        has_supporting_segment=has_segment,
                                        support_segments=[snippet] if snippet else [],
                                    )
                                )

        # Fallback to top-level output_text if SDK exposed it without structured blocks
        if not text_parts and raw_dict.get("output_text"):
            text_parts.append(str(raw_dict["output_text"]))

        # Preserve consulted search sources separately; do NOT count them as answer citations.
        cited_urls = {c.url for c in citations}
        retrieved_sources: list[CitationItem] = []
        seen_source_urls: set[str] = set()
        consulted_sources_meta: list[dict[str, Any]] = []
        for src in consulted_sources_raw:
            src_url = (src.get("url") or "").strip()
            if not src_url:
                continue
            src_title = (src.get("title") or "").strip()
            is_cited_in_answer = src_url in cited_urls
            if src_url not in seen_source_urls:
                seen_source_urls.add(src_url)
                retrieved_sources.append(
                    CitationItem(
                        url=src_url,
                        title=src_title,
                        source_type="search_source",
                        is_explicit_citation=False,
                        has_supporting_segment=False,
                    )
                )
                consulted_sources_meta.append(
                    {
                        "url": src_url,
                        "title": src_title,
                        "cited_in_answer": is_cited_in_answer,
                    }
                )

        usage_raw = raw_dict.get("usage") if isinstance(raw_dict.get("usage"), dict) else {}
        input_details = usage_raw.get("input_tokens_details") if isinstance(usage_raw.get("input_tokens_details"), dict) else {}
        output_details = usage_raw.get("output_tokens_details") if isinstance(usage_raw.get("output_tokens_details"), dict) else {}
        unique_queries = list(dict.fromkeys(search_queries))
        # OpenAI billable web search actions come from actual web_search_call output items (never assumed = 1).
        usage = UsageInfo(
            input_tokens=usage_raw.get("input_tokens"),
            output_tokens=usage_raw.get("output_tokens"),
            total_tokens=usage_raw.get("total_tokens"),
            cached_input_tokens=input_details.get("cached_tokens"),
            reasoning_tokens=output_details.get("reasoning_tokens"),
            search_calls=search_calls,
            search_queries_count=len(unique_queries) if unique_queries else None,
            billable_search_actions=search_calls,
            http_status=200,
            raw_usage=usage_raw,
        )

        search_executed = search_calls > 0
        search_metadata = {
            "response_id": raw_dict.get("id", ""),
            "status": raw_dict.get("status", ""),
            "search_status": "executed" if search_executed else "not_executed",
            "tool_choice": tool_choice_used or "",
            "include_requested": ["web_search_call.action.sources"],
            "search_calls": search_calls,
            "search_queries": list(dict.fromkeys(search_queries)),
            "url_citations_count": len(citations),
            "consulted_sources_count": len(retrieved_sources),
            "uncited_sources_count": sum(1 for s in consulted_sources_meta if not s["cited_in_answer"]),
            "consulted_sources": consulted_sources_meta,
            "citation_definition": (
                "Only explicit OpenAI url_citation annotations count as answer citations. "
                "web_search_call action.sources are stored separately as retrieved sources."
            ),
        }

        return ProviderResult(
            platform=cls.platform_name,
            model=model_id,
            question=question,
            answer="\n\n".join(text_parts).strip(),
            search_executed=search_executed,
            citations=citations,
            retrieved_sources=retrieved_sources,
            search_metadata=search_metadata,
            execution_timestamp=datetime.now(timezone.utc),
            execution_status=ExecutionStatus.SUCCESS,
            usage=usage,
            raw_response=raw_dict,
            latency_ms=latency_ms,
            is_mock=False,
        )

    def execute_question(
        self,
        question: str,
        *,
        location_context: Optional[dict[str, str]] = None,
        extra_context: Optional[dict[str, Any]] = None,
    ) -> ProviderResult:
        if not self.api_key:
            raise ProviderAuthError("OPENAI_API_KEY is not configured.")

        try:
            import openai as openai_mod

            OpenAI = openai_mod.OpenAI
            APITimeoutError = openai_mod.APITimeoutError
            RateLimitError = openai_mod.RateLimitError
            APIError = openai_mod.APIError
            AuthenticationError = getattr(openai_mod, "AuthenticationError", ())
            PermissionDeniedError = getattr(openai_mod, "PermissionDeniedError", ())
        except ImportError as exc:
            raise ProviderError("The 'openai' Python package is not installed.") from exc

        # Disable hidden SDK retries so retry policy stays strictly single-layer.
        client_kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "timeout": self.timeout_seconds,
            "max_retries": 0,
        }
        if self.base_url:
            client_kwargs["base_url"] = self.base_url
        client = OpenAI(**client_kwargs)
        tool = self._build_web_search_tool(location_context)
        request_kwargs: dict[str, Any] = {
            "model": self.model,
            "tools": [tool],
            "include": ["web_search_call.action.sources"],
            "input": question,
        }
        tool_choice_label = "auto"
        if self.require_web_search:
            request_kwargs["tool_choice"] = {"type": "web_search"}
            tool_choice_label = "web_search"

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            started = time.monotonic()
            try:
                response = client.responses.create(**request_kwargs)
                latency_ms = int((time.monotonic() - started) * 1000)
                result = self.parse_response(
                    response,
                    question=question,
                    fallback_model=self.model,
                    latency_ms=latency_ms,
                    tool_choice_used=tool_choice_label,
                )
                if not result.answer.strip():
                    raise ProviderError("OpenAI returned an empty answer.")
                if not result.search_executed:
                    logger.warning(
                        "OpenAI response completed without executing web_search (model=%s, tool_choice=%s).",
                        result.model,
                        tool_choice_label,
                    )
                return result
            except (AuthenticationError, PermissionDeniedError) as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                status_code = getattr(exc, "status_code", None)
                safe_msg = redact_secrets(str(exc))
                logger.error("OpenAI authentication/permission error: %s", safe_msg)
                raise ProviderAuthError(
                    safe_msg,
                    http_status=int(status_code) if isinstance(status_code, int) else None,
                    error_category="auth_error",
                    latency_ms=elapsed_ms,
                ) from exc
            except RateLimitError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                logger.warning("OpenAI rate limit on attempt %s: %s", attempt + 1, safe_msg)
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
                    continue
                raise ProviderRateLimitError(
                    safe_msg,
                    http_status=429,
                    error_category="rate_limit",
                    latency_ms=elapsed_ms,
                ) from exc
            except APITimeoutError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                logger.warning("OpenAI timeout on attempt %s: %s", attempt + 1, safe_msg)
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
                    continue
                raise ProviderTimeoutError(
                    safe_msg,
                    http_status=504,
                    error_category="timeout",
                    latency_ms=elapsed_ms,
                ) from exc
            except ProviderError:
                raise
            except APIError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                status_code = getattr(exc, "status_code", None)
                code_int = int(status_code) if isinstance(status_code, int) else None
                if code_int in {401, 403}:
                    logger.error("OpenAI auth API error (%s): %s", code_int, safe_msg)
                    raise ProviderAuthError(
                        safe_msg,
                        http_status=code_int,
                        error_category="auth_error",
                        latency_ms=elapsed_ms,
                    ) from exc
                logger.error("OpenAI API error: %s", safe_msg)
                raise ProviderError(
                    safe_msg,
                    http_status=code_int,
                    error_category=f"http_{code_int}" if code_int else "api_error",
                    latency_ms=elapsed_ms,
                ) from exc
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                logger.exception("Unexpected OpenAI execution error")
                raise ProviderError(
                    safe_msg,
                    error_category="unexpected_error",
                    latency_ms=elapsed_ms,
                ) from exc

        raise ProviderError(str(last_exc or "OpenAI execution failed"))
