"""Tests for consistent Business Selection UX, scoping, and tampering protection across Benchmark Questions and Competitors."""
from html import escape

import pytest
from django.urls import reverse

from apps.businesses.models import Business, BusinessService, Competitor
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.prompts.services.question_generator import GeneratedQuestion


@pytest.fixture
def multi_business_setup(business_a, customer_b):
    """Add a second business for customer_a and an isolated business for customer_b."""
    business_a2 = Business.objects.create(
        owner=business_a.owner,
        name="Emerald Dental Studio",
        website_url="https://www.emeralddental.in",
        category="Dental Clinic",
        description="Implant and cosmetic dentistry in Bengaluru.",
        country="India",
        state="Karnataka",
        city="Bengaluru",
        contact_email="care@emeralddental.in",
    )
    BusinessService.objects.create(business=business_a2, name="Dental Implants")
    BusinessService.objects.create(business=business_a2, name="Clear Aligners")
    a2_prompt = GeoPrompt.objects.create(
        business=business_a2,
        question_text="Where can I get clear aligners in Bengaluru?",
        category="service",
        source="manual",
        is_active=False,
    )
    a2_comp = Competitor.objects.create(
        business=business_a2,
        name="Clove Dental Bengaluru",
        website_url="https://clovedental.in",
        category="Dental Clinic",
        location="Bengaluru",
    )
    business_b = Business.objects.create(
        owner=customer_b,
        name="Harbour Law Chambers",
        website_url="https://www.harbourlaw.in",
        category="Law Firm",
        description="Corporate legal advisory in Mumbai.",
        country="India",
        state="Maharashtra",
        city="Mumbai",
        contact_email="desk@harbourlaw.in",
    )
    return {
        "business_a": business_a,
        "business_a2": business_a2,
        "a2_prompt": a2_prompt,
        "a2_comp": a2_comp,
        "business_b": business_b,
    }


@pytest.mark.django_db
def test_empty_state_when_customer_has_no_businesses(client, customer_b):
    client.force_login(customer_b)
    for url_name in ("prompts:index", "businesses:competitors_index", "businesses:competitor_create_index"):
        resp = client.get(reverse(url_name))
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert "No businesses registered yet" in html
        assert reverse("businesses:create") in html
        assert 'id="businessSelectorDropdown"' not in html
        assert 'id="sidebarBusinessDropdown"' not in html


@pytest.mark.django_db
def test_single_business_keeps_sidebar_switcher_selected_and_disabled(client, customer_a, business_a):
    client.force_login(customer_a)
    for url in (
        reverse("dashboard:visibility", args=[business_a.id]) + "?tab=questions",
        reverse("businesses:competitor_create", args=[business_a.id]),
        reverse("dashboard:visibility", args=[business_a.id]) + "?tab=competitors",
    ):
        resp = client.get(url)
        assert resp.status_code == 200
        html = resp.content.decode("utf-8")
        assert 'id="businessSelectorDropdown"' not in html
        assert "Active Business" in html
        assert "Add Business" in html
        assert escape(business_a.name) in html


@pytest.mark.django_db
def test_index_routes_redirect_to_selected_business(client, customer_a, multi_business_setup):
    biz_a2 = multi_business_setup["business_a2"]
    client.force_login(customer_a)
    session = client.session
    session["selected_business_id"] = biz_a2.id
    session.save()

    assert client.get(reverse("prompts:index")).url == reverse("prompts:list", args=[biz_a2.id])
    assert client.get(reverse("businesses:competitors_index")).url == reverse("businesses:competitors", args=[biz_a2.id])
    assert client.get(reverse("businesses:competitor_create_index")).url == reverse("businesses:competitor_create", args=[biz_a2.id])


@pytest.mark.django_db
def test_multi_business_selector_switches_cleanly_without_cross_business_leakage(client, customer_a, multi_business_setup):
    biz_a = multi_business_setup["business_a"]
    biz_a2 = multi_business_setup["business_a2"]
    biz_b = multi_business_setup["business_b"]
    client.force_login(customer_a)

    # Consolidated AI Visibility — Questions tab for Business A (sidebar switch links preserve tab!)
    resp_a = client.get(reverse("prompts:list", args=[biz_a.id]), follow=True)
    html_a = resp_a.content.decode("utf-8")
    assert resp_a.status_code == 200
    assert 'id="businessSelectorDropdown"' not in html_a
    assert 'id="sidebarBusinessDropdown"' in html_a
    assert f'/switch/{biz_a2.id}/?target=visibility_questions' in html_a
    assert escape(biz_a.name) in html_a
    assert escape(biz_a2.name) in html_a  # available in sidebar dropdown
    assert escape(biz_b.name) not in html_a  # other tenant excluded
    assert "Which are the best cardiology hospitals in Hyderabad?" in html_a
    assert "Where can I get clear aligners in Bengaluru?" not in html_a
    assert client.session["selected_business_id"] == biz_a.id

    # Sidebar switch with ?target=prompts stays on AI Visibility Questions tab for Business A2
    sw_prompts = client.get(f"{reverse('dashboard:switch_business', args=[biz_a2.id])}?target=prompts")
    assert sw_prompts.status_code == 302
    assert sw_prompts.url == f"{reverse('dashboard:visibility', args=[biz_a2.id])}?tab=questions"

    # Unknown ?target= safely falls back to dashboard:overview (no open redirect)
    sw_bad = client.get(f"{reverse('dashboard:switch_business', args=[biz_a2.id])}?target=https://evil.example")
    assert sw_bad.status_code == 302
    assert sw_bad.url == reverse("dashboard:overview")

    # Cross-tenant switch blocked with 404
    assert client.get(f"{reverse('dashboard:switch_business', args=[biz_b.id])}?target=prompts").status_code == 404

    # Switch to AI Visibility Questions — Business A2
    resp_a2 = client.get(reverse("prompts:list", args=[biz_a2.id]), follow=True)
    html_a2 = resp_a2.content.decode("utf-8")
    assert resp_a2.status_code == 200
    assert "AI Visibility &mdash; Emerald Dental Studio" in html_a2
    assert "Where can I get clear aligners in Bengaluru?" in html_a2
    assert "Which are the best cardiology hospitals in Hyderabad?" not in html_a2
    assert "e.g. Which are the best dental clinic options in Bengaluru?" in html_a2
    assert client.session["selected_business_id"] == biz_a2.id
    assert 'id="sidebarBusinessDropdown"' in html_a2
    assert 'disabled aria-disabled="true"' not in html_a2

    # Add Competitor — Business A defaults & sidebar preserves competitor_create target
    comp_a = client.get(reverse("businesses:competitor_create", args=[biz_a.id]))
    html_comp_a = comp_a.content.decode("utf-8")
    assert comp_a.status_code == 200
    assert 'id="businessSelectorDropdown"' not in html_comp_a
    assert f'/switch/{biz_a2.id}/?target=competitor_create' in html_comp_a
    assert biz_b.name not in html_comp_a
    assert 'value="Multispeciality Hospital"' in html_comp_a
    assert 'value="Hyderabad"' in html_comp_a
    assert client.session["selected_business_id"] == biz_a.id

    # Sidebar switch with ?target=competitor_create stays on Add Competitor for Business A2
    sw_comp_add = client.get(f"{reverse('dashboard:switch_business', args=[biz_a2.id])}?target=competitor_create")
    assert sw_comp_add.status_code == 302
    assert sw_comp_add.url == reverse("businesses:competitor_create", args=[biz_a2.id])

    # Sidebar switch with ?target=competitors stays on AI Visibility Competitors tab
    sw_comp_list = client.get(f"{reverse('dashboard:switch_business', args=[biz_a2.id])}?target=competitors")
    assert sw_comp_list.status_code == 302
    assert sw_comp_list.url == f"{reverse('dashboard:visibility', args=[biz_a2.id])}?tab=competitors"

    # Add Competitor — Business A2 defaults
    comp_a2 = client.get(reverse("businesses:competitor_create", args=[biz_a2.id]))
    html_comp_a2 = comp_a2.content.decode("utf-8")
    assert comp_a2.status_code == 200
    assert "Add Competitor &mdash; Emerald Dental Studio" in html_comp_a2
    assert 'value="Dental Clinic"' in html_comp_a2
    assert 'value="Bengaluru"' in html_comp_a2
    assert client.session["selected_business_id"] == biz_a2.id
    assert biz_a2.name in html_comp_a2


@pytest.mark.django_db
def test_prompt_actions_and_generation_stay_scoped_to_selected_business(client, customer_a, multi_business_setup, monkeypatch):
    biz_a = multi_business_setup["business_a"]
    biz_a2 = multi_business_setup["business_a2"]
    client.force_login(customer_a)

    initial_a_prompts = biz_a.geo_prompts.count()
    initial_a_versions = biz_a.prompt_set_versions.count()

    # Template auto-generation on Business A2 uses Bengaluru / dental profile
    gen_resp = client.post(
        reverse("prompts:generate", args=[biz_a2.id]),
        {"business_id": biz_a2.id, "mode": "template", "count": 10},
    )
    assert gen_resp.status_code == 302
    assert biz_a.geo_prompts.count() == initial_a_prompts
    a2_generated = list(biz_a2.geo_prompts.filter(source="template"))
    assert len(a2_generated) == 10
    assert all("bengaluru" in p.question_text.lower() for p in a2_generated)

    # AI-assisted generation passes business_name and Business A2 profile
    captured = {}

    def fake_ai(**kwargs):
        captured.update(kwargs)
        return [
            GeneratedQuestion(text="Who offers gentle aligner checkups in Bengaluru?", category="service", source="ai_assisted")
        ]

    monkeypatch.setattr("apps.prompts.views.generate_ai_assisted_questions", fake_ai)
    client.post(
        reverse("prompts:generate", args=[biz_a2.id]),
        {"business_id": biz_a2.id, "mode": "ai_assisted", "count": 10},
    )
    assert captured["business_name"] == biz_a2.name
    assert captured["business_category"] == "Dental Clinic"
    assert captured["city"] == "Bengaluru"
    assert set(captured["services"]) == {"Dental Implants", "Clear Aligners"}

    # Custom question creation
    client.post(
        reverse("prompts:create", args=[biz_a2.id]),
        {"business_id": biz_a2.id, "question_text": "Best smile design clinic in Indiranagar?", "category": "location", "is_active": "on"},
    )
    custom_q = GeoPrompt.objects.get(business=biz_a2, question_text="Best smile design clinic in Indiranagar?")
    assert biz_a.geo_prompts.count() == initial_a_prompts

    # Edit
    client.post(
        reverse("prompts:edit", args=[biz_a2.id, custom_q.id]),
        {"business_id": biz_a2.id, "question_text": "Top smile design dentist in Indiranagar?", "category": "commercial", "is_active": "on"},
    )
    custom_q.refresh_from_db()
    assert custom_q.question_text == "Top smile design dentist in Indiranagar?"

    # HTMX Toggle
    toggle_resp = client.post(
        reverse("prompts:toggle", args=[biz_a2.id, custom_q.id]),
        {"business_id": biz_a2.id},
        HTTP_HX_REQUEST="true",
    )
    assert toggle_resp.status_code == 200
    custom_q.refresh_from_db()
    assert custom_q.is_active is False

    # Approve benchmark version for Business A2 only
    approve_resp = client.post(
        reverse("prompts:approve", args=[biz_a2.id]),
        {"business_id": biz_a2.id, "label": "Emerald v1", "notes": "Bengaluru launch"},
    )
    assert approve_resp.status_code == 302
    assert PromptSetVersion.objects.filter(business=biz_a2).count() == 1
    assert PromptSetVersion.objects.get(business=biz_a2).label == "Emerald v1"
    assert biz_a.prompt_set_versions.count() == initial_a_versions

    # Delete custom question from Business A2
    client.post(reverse("prompts:delete", args=[biz_a2.id, custom_q.id]), {"business_id": biz_a2.id})
    assert not GeoPrompt.objects.filter(pk=custom_q.id).exists()
    assert biz_a.geo_prompts.count() == initial_a_prompts


@pytest.mark.django_db
def test_competitor_create_list_edit_delete_scoped_and_editable_defaults(client, customer_a, multi_business_setup):
    biz_a = multi_business_setup["business_a"]
    biz_a2 = multi_business_setup["business_a2"]
    client.force_login(customer_a)
    initial_a_comps = biz_a.competitors.count()

    # Override defaults independently
    create_resp = client.post(
        reverse("businesses:competitor_create", args=[biz_a2.id]),
        {
            "business_id": biz_a2.id,
            "name": "Sabka Dentist",
            "website_url": "https://sabkadentist.com",
            "category": "Cosmetic Dentistry",
            "location": "Indiranagar, Bengaluru",
            "alternative_names_text": "SabkaDentist",
            "is_active": "on",
        },
    )
    assert create_resp.status_code == 302
    assert create_resp.url == reverse("businesses:competitors", args=[biz_a2.id])
    comp = Competitor.objects.get(business=biz_a2, name="Sabka Dentist")
    assert comp.category == "Cosmetic Dentistry"
    assert comp.location == "Indiranagar, Bengaluru"
    assert biz_a.competitors.count() == initial_a_comps

    list_html = client.get(reverse("businesses:competitors", args=[biz_a2.id]), follow=True).content.decode("utf-8")
    assert "Sabka Dentist" in list_html
    assert "Apollo Hospitals Hyderabad" not in list_html

    # Edit
    client.post(
        reverse("businesses:competitor_edit", args=[biz_a2.id, comp.id]),
        {
            "business_id": biz_a2.id,
            "name": "Sabka Dentist Studio",
            "website_url": "https://sabkadentist.com",
            "category": "Family Dental Care",
            "location": "Koramangala, Bengaluru",
            "alternative_names_text": "SabkaDentist",
            "is_active": "on",
        },
    )
    comp.refresh_from_db()
    assert comp.name == "Sabka Dentist Studio"
    assert comp.location == "Koramangala, Bengaluru"

    # Delete
    client.post(reverse("businesses:competitor_delete", args=[biz_a2.id, comp.id]), {"business_id": biz_a2.id})
    assert not Competitor.objects.filter(pk=comp.id).exists()
    assert biz_a.competitors.count() == initial_a_comps


@pytest.mark.django_db
def test_tampered_business_id_and_cross_business_access_rejected(client, customer_a, multi_business_setup):
    biz_a = multi_business_setup["business_a"]
    biz_a2 = multi_business_setup["business_a2"]
    biz_b = multi_business_setup["business_b"]
    a2_prompt = multi_business_setup["a2_prompt"]
    a2_comp = multi_business_setup["a2_comp"]
    client.force_login(customer_a)

    initial_a_prompts = biz_a.geo_prompts.count()
    initial_a2_prompts = biz_a2.geo_prompts.count()
    initial_a_comps = biz_a.competitors.count()
    initial_a2_comps = biz_a2.competitors.count()
    initial_a2_versions = biz_a2.prompt_set_versions.count()

    # Cross-tenant URL access is always 404
    assert client.get(reverse("prompts:list", args=[biz_b.id])).status_code == 404
    assert client.get(reverse("businesses:competitors", args=[biz_b.id])).status_code == 404
    assert client.get(reverse("businesses:competitor_create", args=[biz_b.id])).status_code == 404
    assert client.post(reverse("businesses:competitor_create", args=[biz_b.id]), {"name": "Rogue"}).status_code == 404

    # Cross-business child ID under wrong owned business URL is 404
    assert client.get(reverse("prompts:edit", args=[biz_a.id, a2_prompt.id])).status_code == 404
    assert client.post(reverse("prompts:delete", args=[biz_a.id, a2_prompt.id]), {"business_id": biz_a.id}).status_code == 404
    assert client.get(reverse("businesses:competitor_edit", args=[biz_a.id, a2_comp.id])).status_code == 404
    assert client.post(reverse("businesses:competitor_delete", args=[biz_a.id, a2_comp.id]), {"business_id": biz_a.id}).status_code == 404

    # Tampered POST business_id (another owned business, foreign business, non-numeric) is 403
    for tampered in (str(biz_a2.id), str(biz_b.id), "invalid"):
        assert client.post(
            reverse("prompts:create", args=[biz_a.id]),
            {"business_id": tampered, "question_text": "Injected?", "category": "custom", "is_active": "on"},
        ).status_code == 403
        assert client.post(
            reverse("prompts:generate", args=[biz_a.id]),
            {"business_id": tampered, "mode": "template", "count": 10},
        ).status_code == 403
        assert client.post(
            reverse("prompts:approve", args=[biz_a.id]),
            {"business_id": tampered, "label": "Spoofed"},
        ).status_code == 403
        assert client.post(
            reverse("prompts:toggle", args=[biz_a2.id, a2_prompt.id]),
            {"business_id": tampered if tampered != str(biz_a2.id) else str(biz_a.id)},
        ).status_code == 403
        assert client.post(
            reverse("prompts:delete", args=[biz_a2.id, a2_prompt.id]),
            {"business_id": tampered if tampered != str(biz_a2.id) else str(biz_a.id)},
        ).status_code == 403
        assert client.post(
            reverse("businesses:competitor_create", args=[biz_a.id]),
            {"business_id": tampered, "name": "Spoofed Rival", "category": "Hospital", "location": "Nowhere"},
        ).status_code == 403
        assert client.post(
            reverse("businesses:competitor_edit", args=[biz_a2.id, a2_comp.id]),
            {"business_id": tampered if tampered != str(biz_a2.id) else str(biz_a.id), "name": "Hijacked"},
        ).status_code == 403
        assert client.post(
            reverse("businesses:competitor_delete", args=[biz_a2.id, a2_comp.id]),
            {"business_id": tampered if tampered != str(biz_a2.id) else str(biz_a.id)},
        ).status_code == 403

    # Verify zero mutations occurred
    assert biz_a.geo_prompts.count() == initial_a_prompts
    assert biz_a2.geo_prompts.count() == initial_a2_prompts
    assert biz_a.competitors.count() == initial_a_comps
    assert biz_a2.competitors.count() == initial_a2_comps
    assert biz_a2.prompt_set_versions.count() == initial_a2_versions
    assert GeoPrompt.objects.filter(pk=a2_prompt.id).exists()
    assert Competitor.objects.filter(pk=a2_comp.id).exists()
    assert not Competitor.objects.filter(name="Spoofed Rival").exists()
