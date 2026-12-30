"""Google Gemini API provider using the official google-genai SDK with Google Search grounding.

Reference: https://ai.google.dev/gemini-api/docs/google-search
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


def _first_not_none(mapping: dict[str, Any], *keys: str) -> Any:
    """Return the first present non-None value (preserving valid 0 integers)."""
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _to_plain_dict(obj: Any) -> Any:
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


class GeminiProvider(BaseAIProvider):
    """Reusable Gemini API client with Google Search grounding metadata extraction."""

    platform_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        timeout_seconds: int = 60,
        max_retries: int = 0,
        base_url: str = "",
    ) -> None:
        """Initialize Gemini provider.

        `max_retries` defaults to 0 so retry orchestration stays strictly in a single
        layer (Celery task / monitoring orchestrator) without nested retry multiplication.
        `base_url` is optional and only overrides the SDK endpoint when explicitly set.
        """
        super().__init__(
            api_key=api_key,
            model=model or "gemini-2.5-flash",
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )
        self.base_url = (base_url or "").strip()

    @classmethod
    def parse_response(
        cls,
        raw_payload: Any,
        question: str,
        fallback_model: str = "gemini-2.5-flash",
        latency_ms: int = 0,
    ) -> ProviderResult:
        """Normalize a google-genai response object or JSON dict into ProviderResult.

        Strictly separates:
        - `citations`: Grounding chunks that have explicit `grounding_supports` segments.
        - `retrieved_sources`: ALL grounding chunks returned by Google Search grounding,
          annotated with `has_supporting_segment=True/False` and `chunk_index`.
        Missing or empty grounding metadata is preserved as an explicit `grounding_status`.
        """
        raw_dict = _to_plain_dict(raw_payload) if not isinstance(raw_payload, dict) else raw_payload
        if not isinstance(raw_dict, dict):
            raise ProviderError("Malformed Gemini response: expected a JSON object.")
        model_id = raw_dict.get("model_version") or raw_dict.get("model") or fallback_model

        candidates_raw = raw_dict.get("candidates")
        if candidates_raw is None:
            candidates: list[Any] = []
        elif isinstance(candidates_raw, list):
            candidates = candidates_raw
        else:
            raise ProviderError("Malformed Gemini response: 'candidates' must be a list.")

        if candidates and not isinstance(candidates[0], dict):
            raise ProviderError("Malformed Gemini response: candidate entry must be an object.")
        first_candidate = candidates[0] if candidates else {}

        # Extract text answer
        text_parts: list[str] = []
        content_raw = first_candidate.get("content")
        if content_raw is not None and not isinstance(content_raw, dict):
            raise ProviderError("Malformed Gemini response: candidate 'content' must be an object.")
        content = content_raw or {}
        parts_raw = content.get("parts")
        if parts_raw is not None and not isinstance(parts_raw, list):
            raise ProviderError("Malformed Gemini response: content 'parts' must be a list.")
        for part in parts_raw or []:
            if isinstance(part, dict) and part.get("text"):
                text_parts.append(part["text"])
        if not text_parts and raw_dict.get("text"):
            text_parts.append(str(raw_dict["text"]))
        answer_text = "\n\n".join(text_parts).strip()

        # Extract grounding metadata (preserve exact absence vs empty metadata state)
        has_grounding_key = (
            "grounding_metadata" in first_candidate
            or "groundingMetadata" in first_candidate
        )
        grounding_raw = (
            first_candidate.get("grounding_metadata")
            if "grounding_metadata" in first_candidate
            else first_candidate.get("groundingMetadata")
        )
        grounding = grounding_raw if isinstance(grounding_raw, dict) else {}

        web_search_queries = (
            grounding.get("web_search_queries")
            or grounding.get("webSearchQueries")
            or []
        )
        grounding_chunks = (
            grounding.get("grounding_chunks")
            or grounding.get("groundingChunks")
            or []
        )
        grounding_supports = (
            grounding.get("grounding_supports")
            or grounding.get("groundingSupports")
            or []
        )
        search_entry_point = (
            grounding.get("search_entry_point")
            or grounding.get("searchEntryPoint")
            or {}
        )
        rendered_suggestions = (
            search_entry_point.get("rendered_content")
            or search_entry_point.get("renderedContent")
            or ""
        )

        # Build chunk index -> ALL supporting text segments map
        chunk_segments: dict[int, list[dict[str, Any]]] = {}
        for support in grounding_supports:
            if not isinstance(support, dict):
                continue
            segment = support.get("segment") or {}
            indices = (
                support.get("grounding_chunk_indices")
                or support.get("groundingChunkIndices")
                or []
            )
            for idx in indices:
                if isinstance(idx, int) and 0 <= idx < len(grounding_chunks):
                    chunk_segments.setdefault(idx, []).append(segment)

        citations: list[CitationItem] = []
        retrieved_sources: list[CitationItem] = []
        seen_cited_urls: set[str] = set()
        seen_retrieved_urls: set[str] = set()
        supported_chunk_indices: set[int] = set()

        for idx, chunk in enumerate(grounding_chunks):
            if not isinstance(chunk, dict):
                continue
            web_info = chunk.get("web") or {}
            uri = (web_info.get("uri") or web_info.get("url") or "").strip()
            title = (web_info.get("title") or "").strip()
            if not uri:
                continue

            segments = chunk_segments.get(idx) or []
            is_supported = len(segments) > 0
            if is_supported:
                supported_chunk_indices.add(idx)

            primary_seg = segments[0] if segments else {}
            segment_texts = [
                (seg.get("text") or "").strip()
                for seg in segments
                if isinstance(seg, dict) and (seg.get("text") or "").strip()
            ]
            start_idx = primary_seg.get("start_index") if "start_index" in primary_seg else primary_seg.get("startIndex")
            end_idx = primary_seg.get("end_index") if "end_index" in primary_seg else primary_seg.get("endIndex")

            # Always preserve grounding chunk in retrieved_sources
            if uri not in seen_retrieved_urls:
                seen_retrieved_urls.add(uri)
                retrieved_sources.append(
                    CitationItem(
                        url=uri,
                        title=title,
                        start_index=start_idx,
                        end_index=end_idx,
                        snippet=segment_texts[0] if segment_texts else "",
                        source_type="grounding_chunk",
                        is_explicit_citation=False,
                        has_supporting_segment=is_supported,
                        chunk_index=idx,
                        support_segments=segment_texts,
                    )
                )

            # Only promote to explicit answer `citations` when backed by grounding_supports
            if is_supported and uri not in seen_cited_urls:
                seen_cited_urls.add(uri)
                citations.append(
                    CitationItem(
                        url=uri,
                        title=title,
                        start_index=start_idx,
                        end_index=end_idx,
                        snippet=segment_texts[0] if segment_texts else "",
                        source_type="grounding_chunk",
                        is_explicit_citation=True,
                        has_supporting_segment=True,
                        chunk_index=idx,
                        support_segments=segment_texts,
                    )
                )

        search_executed = bool(web_search_queries or grounding_chunks or rendered_suggestions)
        if not has_grounding_key or grounding_raw is None:
            grounding_status = "grounding_metadata_missing"
        elif search_executed:
            grounding_status = "grounded"
        else:
            grounding_status = "grounding_empty"

        has_queries_key = (
            "web_search_queries" in grounding
            or "webSearchQueries" in grounding
        )
        # Never invent a Gemini grounding query count when provider metadata omits web_search_queries.
        queries_count: Optional[int] = len(web_search_queries) if has_queries_key and isinstance(web_search_queries, list) else None
        usage_raw_val = _first_not_none(raw_dict, "usage_metadata", "usageMetadata")
        usage_raw = usage_raw_val if isinstance(usage_raw_val, dict) else {}
        usage = UsageInfo(
            input_tokens=_first_not_none(usage_raw, "prompt_token_count", "promptTokenCount"),
            output_tokens=_first_not_none(usage_raw, "candidates_token_count", "candidatesTokenCount"),
            total_tokens=_first_not_none(usage_raw, "total_token_count", "totalTokenCount"),
            cached_input_tokens=_first_not_none(usage_raw, "cached_content_token_count", "cachedContentTokenCount"),
            reasoning_tokens=_first_not_none(usage_raw, "thoughts_token_count", "thoughtsTokenCount"),
            search_calls=len(web_search_queries) if web_search_queries else (1 if search_executed else 0),
            search_queries_count=queries_count,
            billable_search_actions=queries_count,
            http_status=200,
            raw_usage=usage_raw,
        )

        search_metadata = {
            "web_search_queries": list(web_search_queries),
            "grounding_chunks_count": len(grounding_chunks),
            "supported_chunks_count": len(supported_chunk_indices),
            "unsupported_chunks_count": max(0, len(grounding_chunks) - len(supported_chunk_indices)),
            "grounding_supports_count": len(grounding_supports),
            "search_entry_point_html": rendered_suggestions,
            "grounding_available": bool(grounding),
            "grounding_status": grounding_status,
            "search_status": "executed" if search_executed else "not_executed",
            "citation_definition": (
                "Only Gemini grounding chunks referenced by grounding_supports count as supported "
                "answer citations. All grounding_chunks are preserved separately as retrieved sources."
            ),
        }

        return ProviderResult(
            platform=cls.platform_name,
            model=model_id,
            question=question,
            answer=answer_text,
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
            raise ProviderAuthError("GEMINI_API_KEY is not configured.")

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise ProviderError("The 'google-genai' Python package is not installed.") from exc

        # Enforce configured request timeout (google-genai HttpOptions.timeout expects milliseconds).
        http_options = None
        if hasattr(types, "HttpOptions") and (self.timeout_seconds or self.base_url):
            http_opts_kwargs: dict[str, Any] = {}
            if self.timeout_seconds:
                http_opts_kwargs["timeout"] = int(self.timeout_seconds * 1000)
            if self.base_url:
                http_opts_kwargs["base_url"] = self.base_url
            http_options = types.HttpOptions(**http_opts_kwargs)

        client_kwargs: dict[str, Any] = {"api_key": self.api_key}
        if http_options is not None:
            client_kwargs["http_options"] = http_options
        client = genai.Client(**client_kwargs)

        grounding_tool = types.Tool(google_search=types.GoogleSearch())
        config = types.GenerateContentConfig(
            tools=[grounding_tool],
            temperature=0.2,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            started = time.monotonic()
            try:
                response = client.models.generate_content(
                    model=self.model,
                    contents=question,
                    config=config,
                )
                latency_ms = int((time.monotonic() - started) * 1000)
                result = self.parse_response(
                    response,
                    question=question,
                    fallback_model=self.model,
                    latency_ms=latency_ms,
                )
                if not result.answer.strip():
                    raise ProviderError("Gemini returned an empty answer.")
                if result.search_metadata.get("grounding_status") != "grounded":
                    logger.warning(
                        "Gemini response returned without active grounding (model=%s, grounding_status=%s).",
                        result.model,
                        result.search_metadata.get("grounding_status"),
                    )
                return result
            except TimeoutError as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                logger.warning("Gemini timeout on attempt %s: %s", attempt + 1, safe_msg)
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
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                last_exc = exc
                safe_msg = redact_secrets(str(exc))
                msg = safe_msg.lower()
                exc_name = type(exc).__name__.lower()
                status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                code_int = int(status_code) if isinstance(status_code, int) else None
                if (
                    code_int in {401, 403}
                    or "401" in msg
                    or "403" in msg
                    or "unauthenticated" in msg
                    or "permission_denied" in msg
                    or "api_key_invalid" in msg
                    or "api key not valid" in msg
                ):
                    logger.error("Gemini authentication/permission error: %s", safe_msg)
                    raise ProviderAuthError(
                        safe_msg,
                        http_status=code_int,
                        error_category="auth_error",
                        latency_ms=elapsed_ms,
                    ) from exc
                if code_int == 429 or "429" in msg or "resource_exhausted" in msg or "rate limit" in msg:
                    logger.warning("Gemini rate limit on attempt %s: %s", attempt + 1, safe_msg)
                    if attempt < self.max_retries:
                        time.sleep(min(2 ** attempt, 8))
                        continue
                    raise ProviderRateLimitError(
                        safe_msg,
                        http_status=429,
                        error_category="rate_limit",
                        latency_ms=elapsed_ms,
                    ) from exc
                if "timeout" in msg or "timed out" in msg or "deadline" in msg or "timeout" in exc_name:
                    logger.warning("Gemini timeout on attempt %s: %s", attempt + 1, safe_msg)
                    if attempt < self.max_retries:
                        time.sleep(min(2 ** attempt, 8))
                        continue
                    raise ProviderTimeoutError(
                        safe_msg,
                        http_status=504,
                        error_category="timeout",
                        latency_ms=elapsed_ms,
                    ) from exc
                logger.error("Gemini API error: %s", safe_msg)
                raise ProviderError(
                    safe_msg,
                    http_status=code_int,
                    error_category=f"http_{code_int}" if code_int else "api_error",
                    latency_ms=elapsed_ms,
                ) from exc

        raise ProviderError(str(last_exc or "Gemini execution failed"))
