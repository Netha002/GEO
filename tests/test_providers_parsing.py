"""Tests for OpenAI Responses API parsing, Gemini Google Search grounding parsing,
citation vs retrieved-source separation, web search enforcement, and secret redaction."""
import json
import sys
import types
from pathlib import Path

from config.logging_utils import redact_secrets
from integrations.base_provider import ExecutionStatus
from integrations.gemini_provider import GeminiProvider
from integrations.openai_provider import OpenAIProvider

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def test_openai_responses_api_parsing():
    raw = json.loads((FIXTURES_DIR / "openai_sample_response.json").read_text(encoding="utf-8"))
    result = OpenAIProvider.parse_response(raw, question="Which are the best cardiology hospitals in Hyderabad?")

    assert result.platform == "openai"
    assert result.model == "gpt-4o-mini-2025-07-18"
    assert result.execution_status == ExecutionStatus.SUCCESS
    assert result.search_executed is True
    assert result.search_metadata["search_status"] == "executed"
    assert "Deccan Heart & Multispeciality Hospital" in result.answer
    assert len(result.citations) == 3
    assert all(c.is_explicit_citation is True for c in result.citations)
    assert all(c.source_type == "url_citation" for c in result.citations)
    assert result.citations[1].url == "https://www.deccanheartcare.in/cardiology-hyderabad"
    # Consulted sources preserved separately
    assert len(result.retrieved_sources) == 3
    assert all(s.is_explicit_citation is False and s.source_type == "search_source" for s in result.retrieved_sources)
    assert result.usage.total_tokens == 480
    assert result.usage.search_calls == 1
    assert result.raw_response["id"] == "resp_demo_001"


def test_openai_does_not_count_uncited_search_sources_as_citations():
    raw = {
        "id": "resp_uncited_001",
        "model": "gpt-4o-mini",
        "status": "completed",
        "output": [
            {
                "type": "web_search_call",
                "action": {
                    "type": "search",
                    "query": "best clinics in Hyderabad",
                    "sources": [
                        {"type": "url", "url": "https://www.cited-example.com/page"},
                        {"type": "url", "url": "https://www.consulted-only-example.com/page"},
                    ],
                },
            },
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "See Cited Example for verified details.",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "start_index": 4,
                                "end_index": 17,
                                "url": "https://www.cited-example.com/page",
                                "title": "Cited Example",
                            }
                        ],
                    }
                ],
            },
        ],
        "usage": {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
    }
    result = OpenAIProvider.parse_response(raw, question="Best clinics?")
    assert result.search_executed is True
    assert len(result.citations) == 1
    assert result.citations[0].url == "https://www.cited-example.com/page"
    assert len(result.retrieved_sources) == 2
    assert result.search_metadata["url_citations_count"] == 1
    assert result.search_metadata["consulted_sources_count"] == 2
    assert result.search_metadata["uncited_sources_count"] == 1


def test_openai_handles_response_without_search_execution():
    raw = {
        "id": "resp_nosearch_001",
        "model": "gpt-4o-mini",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "Direct answer without searching."}],
            }
        ],
    }
    result = OpenAIProvider.parse_response(raw, question="Direct?", tool_choice_used="web_search")
    assert result.search_executed is False
    assert result.search_metadata["search_status"] == "not_executed"
    assert result.search_metadata["tool_choice"] == "web_search"
    assert result.citations == []
    assert result.retrieved_sources == []


def test_openai_enforces_web_search_tool_choice_and_single_attempt(monkeypatch):
    captured = {}

    class FakeResponses:
        def create(self, **kwargs):
            captured["request_kwargs"] = kwargs
            return {
                "id": "resp_fake",
                "model": "gpt-4o-mini",
                "output": [
                    {"type": "web_search_call", "action": {"query": "q"}},
                    {"type": "message", "content": [{"type": "output_text", "text": "ok"}]},
                ],
            }

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs
            self.responses = FakeResponses()

    class FakeRateLimitError(Exception):
        pass

    class FakeTimeoutError(Exception):
        pass

    class FakeAPIError(Exception):
        pass

    fake_mod = types.ModuleType("openai")
    fake_mod.OpenAI = FakeOpenAI
    fake_mod.RateLimitError = FakeRateLimitError
    fake_mod.APITimeoutError = FakeTimeoutError
    fake_mod.APIError = FakeAPIError
    monkeypatch.setitem(sys.modules, "openai", fake_mod)

    provider = OpenAIProvider(api_key="sk-test-fake", model="gpt-4o-mini", timeout_seconds=45)
    assert provider.max_retries == 0
    res = provider.execute_question("best hospitals in Hyderabad", location_context={"city": "Hyderabad", "country_code": "IN"})
    assert res.search_executed is True
    assert captured["client_kwargs"]["max_retries"] == 0
    assert captured["client_kwargs"]["timeout"] == 45
    assert captured["request_kwargs"]["tool_choice"] == {"type": "web_search"}
    assert captured["request_kwargs"]["include"] == ["web_search_call.action.sources"]
    assert captured["request_kwargs"]["tools"][0]["type"] == "web_search"
    assert res.search_metadata["include_requested"] == ["web_search_call.action.sources"]


def test_openai_handles_missing_action_sources_safely():
    raw = {
        "id": "resp_no_sources_001",
        "model": "gpt-4o-mini",
        "status": "completed",
        "output": [
            {
                "type": "web_search_call",
                "action": {"type": "search", "query": "best hospitals"},
            },
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Example Hospital is recommended.",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "start_index": 0,
                                "end_index": 16,
                                "url": "https://www.example-hospital.org/",
                                "title": "Example Hospital",
                            }
                        ],
                    }
                ],
            },
        ],
    }
    res = OpenAIProvider.parse_response(raw, question="Best hospitals?")
    assert res.search_executed is True
    assert len(res.citations) == 1
    assert res.citations[0].url == "https://www.example-hospital.org/"
    assert res.retrieved_sources == []
    assert res.search_metadata["consulted_sources_count"] == 0
    assert res.raw_response["id"] == "resp_no_sources_001"


def test_gemini_grounding_metadata_separates_supported_citations_and_retrieved_sources():
    raw = json.loads((FIXTURES_DIR / "gemini_sample_response.json").read_text(encoding="utf-8"))
    result = GeminiProvider.parse_response(raw, question="Which are the best cardiology hospitals in Hyderabad?")

    assert result.platform == "gemini"
    assert result.model == "gemini-2.5-flash"
    assert result.search_executed is True
    assert result.search_metadata["grounding_status"] == "grounded"
    assert "Deccan Heart & Multispeciality Hospital" in result.answer

    # Only chunk 0 has an explicit grounding_supports entry in the fixture!
    assert len(result.citations) == 1
    assert result.citations[0].url == "https://www.deccanheartcare.in/cardiology-hyderabad"
    assert result.citations[0].is_explicit_citation is True
    assert result.citations[0].has_supporting_segment is True
    assert result.citations[0].chunk_index == 0

    # All 3 grounding chunks are preserved separately as retrieved sources
    assert len(result.retrieved_sources) == 3
    assert result.retrieved_sources[0].has_supporting_segment is True
    assert result.retrieved_sources[1].has_supporting_segment is False
    assert result.retrieved_sources[2].has_supporting_segment is False
    assert result.search_metadata["supported_chunks_count"] == 1
    assert result.search_metadata["unsupported_chunks_count"] == 2
    assert "best cardiology hospitals in Hyderabad" in result.search_metadata["web_search_queries"]
    assert "gemini-search-suggestions" in result.search_metadata["search_entry_point_html"]
    assert result.usage.total_tokens == 202


def test_gemini_handles_missing_and_empty_grounding_metadata_explicitly():
    raw_missing = {
        "model_version": "gemini-2.5-flash",
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": "General answer without web grounding."}]}}
        ],
    }
    result_missing = GeminiProvider.parse_response(raw_missing, question="General question?")
    assert result_missing.answer == "General answer without web grounding."
    assert result_missing.search_executed is False
    assert result_missing.citations == []
    assert result_missing.retrieved_sources == []
    assert result_missing.search_metadata["grounding_available"] is False
    assert result_missing.search_metadata["grounding_status"] == "grounding_metadata_missing"

    raw_empty = {
        "model_version": "gemini-2.5-flash",
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "Answer with empty grounding."}]},
                "grounding_metadata": {},
            }
        ],
    }
    result_empty = GeminiProvider.parse_response(raw_empty, question="Empty grounding?")
    assert result_empty.search_executed is False
    assert result_empty.search_metadata["grounding_status"] == "grounding_empty"


def test_gemini_uses_http_options_timeout_in_milliseconds(monkeypatch):
    captured = {}

    class FakeHttpOptions:
        def __init__(self, timeout):
            self.timeout = timeout

    class FakeTool:
        def __init__(self, google_search):
            self.google_search = google_search

    class FakeGoogleSearch:
        pass

    class FakeGenerateContentConfig:
        def __init__(self, tools, temperature):
            self.tools = tools
            self.temperature = temperature

    class FakeModels:
        def generate_content(self, **kwargs):
            return {
                "model_version": "gemini-2.5-flash",
                "candidates": [{"content": {"parts": [{"text": "answer"}]}}],
            }

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs
            self.models = FakeModels()

    fake_google = types.ModuleType("google")
    fake_genai = types.ModuleType("google.genai")
    fake_types = types.ModuleType("google.genai.types")
    fake_types.HttpOptions = FakeHttpOptions
    fake_types.Tool = FakeTool
    fake_types.GoogleSearch = FakeGoogleSearch
    fake_types.GenerateContentConfig = FakeGenerateContentConfig
    fake_genai.Client = FakeClient
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    provider = GeminiProvider(api_key="fake-gemini-key", timeout_seconds=35)
    assert provider.max_retries == 0
    res = provider.execute_question("best hospitals?")
    assert captured["client_kwargs"]["http_options"].timeout == 35000
    assert res.search_metadata["grounding_status"] == "grounding_metadata_missing"


def test_log_secret_redaction():
    leaked = "Authorization: Bearer sk-proj-abc1234567890XYZ api_key=AIzaSyDummyKey123456789012345"
    clean = redact_secrets(leaked)
    assert "sk-proj-" not in clean
    assert "AIzaSy" not in clean
    assert "[REDACTED]" in clean
