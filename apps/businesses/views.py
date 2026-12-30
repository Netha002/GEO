"""Tenant-isolated Business, Service, Brand Alias, and Competitor management views."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import PlanLimitError, check_can_create_business, get_plan_limits
from apps.businesses.forms import BrandAliasForm, BusinessCreateForm, BusinessForm, BusinessServiceForm, CompetitorForm
from apps.businesses.mixins import (
    build_business_selector_options,
    get_tenant_business,
    resolve_selected_business,
    resolve_validated_post_business,
)
from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor
from apps.monitoring.models import MonitoringSchedule
from apps.monitoring.services.provider_availability import get_selectable_providers
from apps.subscriptions.services import deactivate_subscriptions_for_deleted_business, get_client_ip


@customer_required
def business_list(request):
    query = (request.GET.get("q") or "").strip()
    qs = (
        Business.objects.filter(owner=request.user)
        .annotate(
            services_count=Count("services", distinct=True),
            competitors_count=Count("competitors", distinct=True),
            prompts_count=Count("geo_prompts", filter=Q(geo_prompts__is_active=True), distinct=True),
            runs_count=Count("monitoring_runs", distinct=True),
        )
        .order_by("-created_at")
    )
    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(city__icontains=query) | Q(category__icontains=query))

    page_obj = Paginator(qs, 10).get_page(request.GET.get("page"))
    return render(request, "businesses/list.html", {"page_obj": page_obj, "query": query})


@customer_required
def business_create(request):
    from apps.accounts.plans import get_usage_summary

    can_create = True
    block_reason = ""
    try:
        check_can_create_business(request.user)
    except PlanLimitError as exc:
        can_create = False
        block_reason = str(exc)

    if request.method == "POST":
        if not can_create:
            messages.error(request, block_reason)
            return redirect("businesses:list")
        # Accept legacy full-form fields cleanly if posted by existing tests
        if "contact_email" in request.POST or "aliases_text" in request.POST or "description" in request.POST:
            form = BusinessForm(request.POST)
        else:
            form = BusinessCreateForm(request.POST)
        if form.is_valid():
            business = form.save(commit=False)
            business.owner = request.user
            if not business.contact_email:
                business.contact_email = request.user.email
            if not getattr(form, "cleaned_data", {}).get("is_active", True):
                business.is_active = False
            else:
                business.is_active = True
            try:
                business.save()
            except IntegrityError:
                form.add_error("name", "You already have a business registered with this name.")
                return render(
                    request,
                    "businesses/form.html",
                    {"form": form, "is_edit": False, "can_create_business": can_create, "create_block_reason": block_reason},
                )

            for svc in [s.strip() for s in form.cleaned_data.get("services_text", "").split(",") if s.strip()]:
                BusinessService.objects.get_or_create(business=business, name=svc)
            for alias in [a.strip() for a in (form.cleaned_data.get("aliases_text") or "").split(",") if a.strip()]:
                BrandAlias.objects.get_or_create(business=business, alias_name=alias)

            limits = get_plan_limits(request.user, business=business)
            default_platforms = (
                get_selectable_providers(request.user, business=business)
                or [p for p in ("gemini",) if p in limits.allowed_platforms]
                or list(limits.allowed_platforms)[:1]
                or ["gemini"]
            )
            profile = getattr(request.user, "profile", None)
            tz_name = (profile.timezone_name if profile and profile.timezone_name else "") or "Asia/Kolkata"
            MonitoringSchedule.objects.get_or_create(
                business=business,
                defaults={
                    "enabled_platforms": default_platforms,
                    "frequency_days": max(7, limits.min_frequency_days),
                    "schedule_timezone": tz_name,
                    "preferred_local_hour": 6,
                },
            )
            request.session["selected_business_id"] = business.id
            messages.success(request, f"Business '{business.name}' added! Next, generate or add questions to check your AI visibility.")
            return redirect("businesses:detail", business_id=business.id)
    else:
        form = BusinessCreateForm(initial={"country": "India"})
    return render(
        request,
        "businesses/form.html",
        {
            "form": form,
            "is_edit": False,
            "can_create_business": can_create,
            "create_block_reason": block_reason,
            "usage_summary": get_usage_summary(request.user),
        },
    )


@customer_required
def business_detail(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    comp_count = business.competitors.count()
    approved_version = business.prompt_set_versions.filter(is_approved=True, is_current=True).first()
    runs_count = business.monitoring_runs.count()
    setup_steps = {
        "has_competitors": comp_count > 0,
        "has_approved_questions": approved_version is not None,
        "has_monitoring_run": runs_count > 0,
    }
    setup_complete = all(setup_steps.values())
    return render(
        request,
        "businesses/detail.html",
        {
            "business": business,
            "services": business.services.all(),
            "aliases": business.aliases.all(),
            "competitors": business.competitors.all(),
            "service_form": BusinessServiceForm(),
            "alias_form": BrandAliasForm(),
            "setup_steps": setup_steps,
            "setup_complete": setup_complete,
            "approved_version": approved_version,
            "runs_count": runs_count,
        },
    )


@customer_required
def business_edit(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    if request.method == "POST":
        form = BusinessForm(request.POST, instance=business)
        if form.is_valid():
            try:
                form.save()
            except IntegrityError:
                form.add_error("name", "Another business in your account already uses this name.")
                return render(request, "businesses/form.html", {"form": form, "business": business, "is_edit": True})
            messages.success(request, f"Updated '{business.name}'.")
            return redirect("businesses:detail", business_id=business.id)
    else:
        form = BusinessForm(instance=business)
    return render(request, "businesses/form.html", {"form": form, "business": business, "is_edit": True})


@customer_required
@require_POST
def business_delete(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    name = business.name
    with transaction.atomic():
        deactivate_subscriptions_for_deleted_business(
            business,
            actor=request.user,
            ip_address=get_client_ip(request),
            source="customer_portal",
        )
        business.delete()
    if request.session.get("selected_business_id") == business_id:
        request.session.pop("selected_business_id", None)
    messages.success(request, f"Deleted business '{name}'.")
    return redirect("businesses:list")


@customer_required
@require_POST
def service_add(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    form = BusinessServiceForm(request.POST)
    if form.is_valid():
        try:
            svc = form.save(commit=False)
            svc.business = business
            svc.save()
            messages.success(request, f"Added service '{svc.name}'.")
        except IntegrityError:
            messages.warning(request, "That service already exists for this business.")
    else:
        messages.error(request, "Please provide a valid service name.")
    return redirect("businesses:detail", business_id=business.id)


@customer_required
@require_POST
def service_delete(request, business_id: int, service_id: int):
    business = get_tenant_business(request.user, business_id)
    svc = get_object_or_404(BusinessService, pk=service_id, business=business)
    svc.delete()
    messages.success(request, "Service removed.")
    return redirect("businesses:detail", business_id=business.id)


@customer_required
@require_POST
def alias_add(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    form = BrandAliasForm(request.POST)
    if form.is_valid():
        try:
            alias = form.save(commit=False)
            alias.business = business
            alias.save()
            messages.success(request, f"Added brand alias '{alias.alias_name}'.")
        except IntegrityError:
            messages.warning(request, "That alias already exists for this business.")
    else:
        messages.error(request, "Please enter a valid brand alias.")
    return redirect("businesses:detail", business_id=business.id)


@customer_required
@require_POST
def alias_delete(request, business_id: int, alias_id: int):
    business = get_tenant_business(request.user, business_id)
    alias = get_object_or_404(BrandAlias, pk=alias_id, business=business)
    alias.delete()
    messages.success(request, "Brand alias removed.")
    return redirect("businesses:detail", business_id=business.id)


@customer_required
def competitor_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("businesses:competitors", business_id=business.id)
    return render(
        request,
        "businesses/competitor_list.html",
        {"business": None, "page_obj": None, "query": "", "business_selector_options": []},
    )


@customer_required
def competitor_create_index(request):
    business = resolve_selected_business(request)
    if business:
        return redirect("businesses:competitor_create", business_id=business.id)
    return render(
        request,
        "businesses/competitor_form.html",
        {"business": None, "form": None, "is_edit": False, "business_selector_options": []},
    )


@customer_required
def competitor_list(request, business_id: int):
    """Redirect legacy Competitors Setup GET route to consolidated AI Visibility Competitors tab (404 first)."""
    from django.urls import reverse

    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    return redirect(f"{reverse('dashboard:visibility', args=[business.id])}?tab=competitors")


@customer_required
def competitor_create(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    selector_options = build_business_selector_options(request.user, "businesses:competitor_create")
    competitor_count = business.competitors.count()
    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        form = CompetitorForm(request.POST)
        if form.is_valid():
            comp = form.save(commit=False)
            comp.business = business
            try:
                comp.save()
            except IntegrityError:
                form.add_error("name", "This competitor is already configured for this business.")
                return render(
                    request,
                    "businesses/competitor_form.html",
                    {
                        "business": business,
                        "form": form,
                        "is_edit": False,
                        "business_selector_options": selector_options,
                        "competitor_count": competitor_count,
                    },
                )
            messages.success(request, f"Added competitor '{comp.name}' for '{business.name}'.")
            return redirect("businesses:competitors", business_id=business.id)
    else:
        default_location = business.city or business.state or business.country
        form = CompetitorForm(initial={"category": business.category, "location": default_location})
    return render(
        request,
        "businesses/competitor_form.html",
        {
            "business": business,
            "form": form,
            "is_edit": False,
            "business_selector_options": selector_options,
            "competitor_count": competitor_count,
        },
    )


@customer_required
def competitor_edit(request, business_id: int, competitor_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    comp = get_object_or_404(Competitor, pk=competitor_id, business=business)
    if request.method == "POST":
        business = resolve_validated_post_business(request, business_id)
        comp = get_object_or_404(Competitor, pk=competitor_id, business=business)
        form = CompetitorForm(request.POST, instance=comp)
        if form.is_valid():
            try:
                form.save()
            except IntegrityError:
                form.add_error("name", "Another competitor with this name already exists.")
                return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "competitor": comp, "is_edit": True})
            messages.success(request, f"Updated competitor '{comp.name}' for '{business.name}'.")
            return redirect("businesses:competitors", business_id=business.id)
    else:
        form = CompetitorForm(instance=comp)
    return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "competitor": comp, "is_edit": True})


@customer_required
@require_POST
def competitor_delete(request, business_id: int, competitor_id: int):
    business = resolve_validated_post_business(request, business_id)
    comp = get_object_or_404(Competitor, pk=competitor_id, business=business)
    name = comp.name
    comp.delete()
    messages.success(request, f"Removed competitor '{name}' from '{business.name}'.")
    return redirect("businesses:competitors", business_id=business.id)
