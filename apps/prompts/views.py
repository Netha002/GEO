"""GEO question generator, CRUD, activation toggle, and benchmark set versioning views."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import PlanLimitError, check_can_add_questions
from apps.businesses.mixins import (
    build_business_selector_options,
    get_tenant_business,
    resolve_selected_business,
    resolve_validated_post_business,
)
from apps.prompts.forms import ApprovePromptSetForm, GenerateQuestionsForm, GeoPromptForm
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.prompts.services.question_generator import (
    generate_ai_assisted_questions,
    generate_template_questions,
)
from apps.monitoring.services.provider_availability import is_provider_admin_enabled
from apps.subscriptions.credit_services import (
    check_can_generate_ai_questions,
    record_non_monitoring_ai_usage,
)
from config.rate_limit import check_rate_limit


@customer_required
def prompt_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("prompts:list", business_id=business.id)
    return render(
        request,
        "prompts/list.html",
        {
            "business": None,
            "business_selector_options": [],
            "business_services": [],
            "page_obj": None,
            "query": "",
            "selected_category": "",
            "selected_status": "",
            "categories": GeoPrompt.CATEGORY_CHOICES,
            "active_count": 0,
            "current_version": None,
            "versions": [],
            "generate_form": None,
            "approve_form": None,
            "create_form": None,
        },
    )


@customer_required
def prompt_list(request, business_id: int):
    """Redirect legacy Questions GET route to consolidated AI Visibility Questions tab (404 first)."""
    from urllib.parse import urlencode
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    params = {"tab": "questions"}
    for key in ("q", "category", "status", "page"):
        val = (request.GET.get(key) or "").strip()
        if val:
            params[key] = val
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?{urlencode(params)}")


@customer_required
@require_POST
def prompt_generate(request, business_id: int):
    business = resolve_validated_post_business(request, business_id)
    form = GenerateQuestionsForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid question generation parameters.")
        return redirect("prompts:list", business_id=business.id)

    mode = form.cleaned_data["mode"]
    count = form.cleaned_data["count"]
    services = list(business.services.values_list("name", flat=True))

    if mode == GenerateQuestionsForm.MODE_AI:
        ok_rl, retry_after = check_rate_limit("qgen_ai_user", str(request.user.id), limit=15, window_seconds=3600)
        if not ok_rl:
            mins = max(1, (retry_after + 59) // 60)
            messages.error(request, f"Too many AI-assisted question generation requests. Please retry in about {mins} minute(s), or use Quick Templates.")
            return redirect("prompts:list", business_id=business.id)
        try:
            check_can_generate_ai_questions(business)
        except PlanLimitError as exc:
            messages.error(request, str(exc))
            return redirect("prompts:list", business_id=business.id)

        def _log_qgen_usage(**kw):
            record_non_monitoring_ai_usage(
                business=business,
                operation_type="question_generation",
                **kw,
            )

        enabled_qgen_providers = [p for p in ("gemini", "openai") if is_provider_admin_enabled(p)]
        generated = generate_ai_assisted_questions(
            business_category=business.category,
            description=business.description,
            city=business.city,
            state=business.state,
            country=business.country,
            services=services,
            target_count=count,
            business_name=business.name,
            usage_callback=_log_qgen_usage,
            allowed_providers=enabled_qgen_providers,
        )
    else:
        ok_rl, retry_after = check_rate_limit("qgen_tpl_user", str(request.user.id), limit=60, window_seconds=3600)
        if not ok_rl:
            mins = max(1, (retry_after + 59) // 60)
            messages.error(request, f"Too many question generation requests. Please retry in about {mins} minute(s).")
            return redirect("prompts:list", business_id=business.id)
        generated = generate_template_questions(
            business_category=business.category,
            city=business.city,
            state=business.state,
            country=business.country,
            services=services,
            target_count=count,
        )

    try:
        remaining_slots = check_can_add_questions(business, add_count=0)
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return redirect("prompts:list", business_id=business.id)

    existing_texts = {t.lower() for t in business.geo_prompts.values_list("question_text", flat=True)}
    order_base = business.geo_prompts.count()
    created_count = 0
    skipped_limit = 0
    for item in generated:
        if item.text.lower() not in existing_texts:
            if created_count >= remaining_slots:
                skipped_limit += 1
                continue
            order_base += 1
            GeoPrompt.objects.create(
                business=business,
                question_text=item.text,
                category=item.category,
                source=item.source,
                is_active=True,
                display_order=order_base,
            )
            existing_texts.add(item.text.lower())
            created_count += 1

    if skipped_limit:
        messages.warning(
            request,
            f"Added {created_count} question(s) for '{business.name}'; skipped {skipped_limit} because your plan limit was reached.",
        )
    else:
        messages.success(
            request,
            f"Generated and added {created_count} new GEO benchmark question(s) for '{business.name}'. Review and approve the benchmark set when ready.",
        )
    return redirect("prompts:list", business_id=business.id)


@customer_required
@require_POST
def prompt_create(request, business_id: int):
    business = resolve_validated_post_business(request, business_id)
    try:
        check_can_add_questions(business, add_count=1)
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return redirect("prompts:list", business_id=business.id)
    form = GeoPromptForm(request.POST, business=business)
    if form.is_valid():
        prompt = form.save(commit=False)
        prompt.business = business
        prompt.source = GeoPrompt.SRC_MANUAL
        prompt.display_order = business.geo_prompts.count() + 1
        prompt.save()
        messages.success(request, f"Custom question added for '{business.name}'.")
    else:
        messages.error(request, "Please provide a valid question.")
    return redirect("prompts:list", business_id=business.id)


@customer_required
def prompt_edit(request, business_id: int, prompt_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
        form = GeoPromptForm(request.POST, instance=prompt, business=business)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                f"Question updated for '{business.name}'. Remember to approve a new benchmark version to apply changes to future runs.",
            )
            return redirect("prompts:list", business_id=business.id)
    else:
        form = GeoPromptForm(instance=prompt, business=business)
    return render(request, "prompts/form.html", {"business": business, "form": form, "prompt": prompt})


@customer_required
@require_POST
def prompt_toggle(request, business_id: int, prompt_id: int):
    business = resolve_validated_post_business(request, business_id)
    prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
    if not prompt.is_active:
        try:
            check_can_add_questions(business, add_count=1)
        except PlanLimitError as exc:
            messages.error(request, str(exc))
            if request.headers.get("HX-Request"):
                return render(request, "prompts/question_row_partial.html", {"business": business, "prompt": prompt}, status=400)
            return redirect("prompts:list", business_id=business.id)
    prompt.is_active = not prompt.is_active
    prompt.save(update_fields=["is_active", "updated_at"])

    if request.headers.get("HX-Request"):
        return render(request, "prompts/question_row_partial.html", {"business": business, "prompt": prompt})
    return redirect("prompts:list", business_id=business.id)


@customer_required
@require_POST
def prompt_delete(request, business_id: int, prompt_id: int):
    business = resolve_validated_post_business(request, business_id)
    prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
    prompt.delete()
    messages.success(request, f"Question deleted from '{business.name}'.")
    return redirect("prompts:list", business_id=business.id)


@customer_required
@require_POST
def prompt_approve_set(request, business_id: int):
    business = resolve_validated_post_business(request, business_id)
    form = ApprovePromptSetForm(request.POST)
    if form.is_valid():
        try:
            version = PromptSetVersion.create_approved_snapshot(
                business=business,
                user=request.user,
                label=form.cleaned_data.get("label", ""),
                notes=form.cleaned_data.get("notes", ""),
            )
            messages.success(
                request,
                f"Approved Benchmark Set v{version.version_number} for '{business.name}' with {version.question_count} active questions.",
            )
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect("prompts:list", business_id=business.id)
