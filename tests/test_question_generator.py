"""Tests for GEO template and AI-assisted benchmark question generation with count completion."""
import json
import sys
import types

from apps.prompts.services.question_generator import (
    generate_ai_assisted_questions,
    generate_template_questions,
)


def test_template_generator_produces_10_to_20_categorized_questions():
    questions = generate_template_questions(
        business_category="Multispeciality Hospital",
        city="Hyderabad",
        state="Telangana",
        country="India",
        services=["Cardiology", "Orthopaedics", "Neurology"],
        target_count=15,
    )
    assert len(questions) == 15
    categories = {q.category for q in questions}
    assert {"location", "service", "commercial", "informational"}.issubset(categories)
    assert all(q.text.endswith("?") for q in questions)
    assert any("Hyderabad" in q.text for q in questions)
    assert any("cardiology" in q.text.lower() for q in questions)


def test_template_generator_completes_requested_count_even_with_single_service():
    questions = generate_template_questions(
        business_category="Dental Clinic",
        city="Pune",
        services=["Dental Implants"],
        target_count=15,
    )
    assert len(questions) == 15
    assert len({q.text.lower() for q in questions}) == 15


def test_ai_assisted_generator_falls_back_cleanly_without_api_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER_MODE", "mock")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    questions = generate_ai_assisted_questions(
        business_category="Dental Clinic",
        description="Implant dentistry",
        city="Pune",
        services=["Dental Implants"],
        target_count=12,
    )
    assert len(questions) == 12


def test_ai_assisted_generator_completes_short_ai_response_with_templates_and_no_duplicates(monkeypatch):
    short_ai_payload = [
        {"text": "Which dental clinic in Pune handles complex implants?", "category": "service"},
        {"text": "Which dental clinic in Pune handles complex implants", "category": "service"},  # duplicate!
        {"text": "What is the best dentist near Baner Pune for root canal?", "category": "location"},
        {"text": "Are there affordable dental implant plans in Pune?", "category": "commercial"},
        {"text": "How do I check dentist accreditation in Pune?", "category": "informational"},
        {"text": "Where can I book painless wisdom tooth removal in Pune?", "category": "service"},
    ]

    class FakeResp:
        output_text = json.dumps(short_ai_payload)

    class FakeResponses:
        def create(self, **kwargs):
            return FakeResp()

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.responses = FakeResponses()

    fake_openai = types.ModuleType("openai")
    fake_openai.OpenAI = FakeOpenAI
    monkeypatch.setitem(sys.modules, "openai", fake_openai)
    monkeypatch.setenv("AI_PROVIDER_MODE", "live")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake")

    questions = generate_ai_assisted_questions(
        business_category="Dental Clinic",
        description="Implant dentistry",
        city="Pune",
        services=["Dental Implants"],
        target_count=15,
    )
    assert len(questions) == 15
    assert sum(1 for q in questions if q.source == "ai_assisted") == 5
    assert sum(1 for q in questions if q.source == "template") == 10
    assert len({q.text.lower().rstrip("?") for q in questions}) == 15
