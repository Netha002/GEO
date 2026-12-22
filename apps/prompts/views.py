"""GEO question generator, CRUD, activation toggle, and benchmark set versioning views."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import PlanLimitError, check_can_add_questions
from apps.businesses.mixins import get_tenant_business
from apps.prompts.forms import ApprovePromptSetForm, GenerateQuestionsForm, GeoPromptForm
from apps.prompts.models import GeoPrompt, PromptSetVersion
from apps.prompts.services.question_generator import (
    generate_ai_assisted_questions,
    generate_template_questions,
)


@customer_required
def prompt_list(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id

    q = (request.GET.get("q") or "").strip()
    cat = (request.GET.get("category") or "").strip()
    status_filter = (request.GET.get("status") or "").strip()

    qs = business.geo_prompts.all().order_by("display_order", "id")
    if q:
        qs = qs.filter(question_text__icontains=q)
    if cat:
        qs = qs.filter(category=cat)
    if status_filter == "active":
        qs = qs.filter(is_active=True)
    elif status_filter == "inactive":
        qs = qs.filter(is_active=False)

    page_obj = Paginator(qs, 20).get_page(request.GET.get("page"))
    current_version = business.prompt_set_versions.filter(is_current=True).first()
    versions = business.prompt_set_versions.all()[:10]

    return render(
        request,
        "prompts/list.html",
        {
            "business": business,
            "page_obj": page_obj,
            "query": q,
            "selected_category": cat,
            "selected_status": status_filter,
            "categories": GeoPrompt.CATEGORY_CHOICES,
            "active_count": business.geo_prompts.filter(is_active=True).count(),
            "current_version": current_version,
            "versions": versions,
            "generate_form": GenerateQuestionsForm(),
            "approve_form": ApprovePromptSetForm(),
            "create_form": GeoPromptForm(),
        },
    )


@customer_required
@require_POST
def prompt_generate(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    form = GenerateQuestionsForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid question generation parameters.")
        return redirect("prompts:list", business_id=business.id)

    mode = form.cleaned_data["mode"]
    count = form.cleaned_data["count"]
    services = list(business.services.values_list("name", flat=True))

    if mode == GenerateQuestionsForm.MODE_AI:
        generated = generate_ai_assisted_questions(
            business_category=business.category,
            description=business.description,
            city=business.city,
            state=business.state,
            country=business.country,
            services=services,
            target_count=count,
        )
    else:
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
            f"Added {created_count} question(s); skipped {skipped_limit} because your plan limit was reached.",
        )
    else:
        messages.success(request, f"Generated and added {created_count} new GEO benchmark question(s). Review and approve the benchmark set when ready.")
    return redirect("prompts:list", business_id=business.id)


@customer_required
@require_POST
def prompt_create(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    try:
        check_can_add_questions(business, add_count=1)
    except PlanLimitError as exc:
        messages.error(request, str(exc))
        return redirect("prompts:list", business_id=business.id)
    form = GeoPromptForm(request.POST)
    if form.is_valid():
        prompt = form.save(commit=False)
        prompt.business = business
        prompt.source = GeoPrompt.SRC_MANUAL
        prompt.display_order = business.geo_prompts.count() + 1
        prompt.save()
        messages.success(request, "Custom question added.")
    else:
        messages.error(request, "Please provide a valid question.")
    return redirect("prompts:list", business_id=business.id)


@customer_required
def prompt_edit(request, business_id: int, prompt_id: int):
    business = get_tenant_business(request.user, business_id)
    prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
    if request.method == "POST":
        form = GeoPromptForm(request.POST, instance=prompt)
        if form.is_valid():
            form.save()
            messages.success(request, "Question updated. Remember to approve a new benchmark version to apply changes to future runs.")
            return redirect("prompts:list", business_id=business.id)
    else:
        form = GeoPromptForm(instance=prompt)
    return render(request, "prompts/form.html", {"business": business, "form": form, "prompt": prompt})


@customer_required
@require_POST
def prompt_toggle(request, business_id: int, prompt_id: int):
    business = get_tenant_business(request.user, business_id)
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
    business = get_tenant_business(request.user, business_id)
    prompt = get_object_or_404(GeoPrompt, pk=prompt_id, business=business)
    prompt.delete()
    messages.success(request, "Question deleted.")
    return redirect("prompts:list", business_id=business.id)


@customer_required
@require_POST
def prompt_approve_set(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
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
                f"Approved Benchmark Set v{version.version_number} with {version.question_count} active questions.",
            )
        except ValueError as exc:
            messages.error(request, str(exc))
    return redirect("prompts:list", business_id=business.id)
