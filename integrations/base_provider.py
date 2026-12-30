"""Normalized data contracts and abstract base class for AI visibility providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class ExecutionStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"


class ProviderError(Exception):
    """Base error for AI provider execution failures."""

    def __init__(
        self,
        message: str = "",
        *,
        http_status: Optional[int] = None,
        error_category: str = "",
        latency_ms: int = 0,
        usage: Optional["UsageInfo"] = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.error_category = error_category
        self.latency_ms = latency_ms
        self.usage = usage


class ProviderRateLimitError(ProviderError):
    """Raised when a provider returns HTTP 429 or quota/rate limit error."""


class ProviderTimeoutError(ProviderError):
    """Raised when a provider request exceeds its configured timeout."""


class ProviderAuthError(ProviderError):
    """Raised when API credentials are missing or invalid."""


@dataclass
class CitationItem:
    url: str
    title: str = ""
    start_index: Optional[int] = None
    end_index: Optional[int] = None
    snippet: str = ""
    source_type: str = "url_citation"  # url_citation | search_source | grounding_chunk | annotation
    is_explicit_citation: bool = True
    has_supporting_segment: bool = False
    chunk_index: Optional[int] = None
    support_segments: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UsageInfo:
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    cached_input_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    search_calls: int = 0
    search_queries_count: Optional[int] = None
    billable_search_actions: Optional[int] = None
    http_status: Optional[int] = None
    error_category: str = ""
    raw_usage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProviderResult:
    """Normalized response contract returned by every AI platform provider.

    Citation contract (methodology v1.1.0):
    - `citations`: Explicit final-answer citations only (OpenAI `url_citation` annotations;
      Gemini `grounding_chunks` referenced by at least one `grounding_supports` entry).
    - `retrieved_sources`: All search-returned / consulted sources (OpenAI `web_search_call.action.sources`;
      all Gemini `grounding_chunks`, with `has_supporting_segment` indicating support status).
    """
    platform: str
    model: str
    question: str
    answer: str
    search_executed: bool
    citations: list[CitationItem] = field(default_factory=list)
    retrieved_sources: list[CitationItem] = field(default_factory=list)
    search_metadata: dict[str, Any] = field(default_factory=dict)
    execution_timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    execution_status: ExecutionStatus = ExecutionStatus.SUCCESS
    usage: UsageInfo = field(default_factory=UsageInfo)
    raw_response: dict[str, Any] = field(default_factory=dict)
    error_message: str = ""
    latency_ms: int = 0
    is_mock: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "model": self.model,
            "question": self.question,
            "answer": self.answer,
            "search_executed": self.search_executed,
            "citations": [c.to_dict() for c in self.citations],
            "retrieved_sources": [s.to_dict() for s in self.retrieved_sources],
            "search_metadata": self.search_metadata,
            "execution_timestamp": self.execution_timestamp.isoformat(),
            "execution_status": self.execution_status.value,
            "usage": self.usage.to_dict(),
            "raw_response": self.raw_response,
            "error_message": self.error_message,
            "latency_ms": self.latency_ms,
            "is_mock": self.is_mock,
        }


class BaseAIProvider(ABC):
    """Abstract provider interface ensuring platform-agnostic monitoring."""

    platform_name: str = ""

    def __init__(
        self,
        api_key: str = "",
        model: str = "",
        timeout_seconds: int = 60,
        max_retries: int = 0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, int(max_retries))

    @abstractmethod
    def execute_question(
        self,
        question: str,
        *,
        location_context: Optional[dict[str, str]] = None,
        extra_context: Optional[dict[str, Any]] = None,
    ) -> ProviderResult:
        """Submit a single GEO benchmark question and return a normalized ProviderResult."""
        raise NotImplementedError
