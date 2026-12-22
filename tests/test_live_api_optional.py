"""Optional live OpenAI & Gemini smoke tests — skipped unless RUN_LIVE_AI_TESTS=True and valid keys are supplied."""
import os
import pytest

from integrations.gemini_provider import GeminiProvider
from integrations.openai_provider import OpenAIProvider

LIVE_ENABLED = os.getenv("RUN_LIVE_AI_TESTS", "False").lower() == "true"


@pytest.mark.skipif(not (LIVE_ENABLED and os.getenv("OPENAI_API_KEY")), reason="Live OpenAI test disabled or key missing")
def test_live_openai_web_search():
    provider = OpenAIProvider(api_key=os.environ["OPENAI_API_KEY"], model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    res = provider.execute_question("Which are the best cardiology hospitals in Hyderabad?")
    assert res.answer
    assert res.platform == "openai"


@pytest.mark.skipif(not (LIVE_ENABLED and os.getenv("GEMINI_API_KEY")), reason="Live Gemini test disabled or key missing")
def test_live_gemini_google_search_grounding():
    provider = GeminiProvider(api_key=os.environ["GEMINI_API_KEY"], model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))
    res = provider.execute_question("Which are the best cardiology hospitals in Hyderabad?")
    assert res.answer
    assert res.platform == "gemini"
