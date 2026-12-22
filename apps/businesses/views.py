"""Tenant-isolated Business, Service, Brand Alias, and Competitor management views."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.permissions import customer_required
from apps.accounts.plans import PlanLimitError, check_can_create_business
from apps.businesses.forms import BrandAliasForm, BusinessForm, BusinessServiceForm, CompetitorForm
from apps.businesses.mixins import get_tenant_business
from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor
from apps.monitoring.models import MonitoringSchedule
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
    if request.method == "POST":
        try:
            check_can_create_business(request.user)
        except PlanLimitError as exc:
            messages.error(request, str(exc))
            return redirect("businesses:list")
        form = BusinessForm(request.POST)
        if form.is_valid():
            business = form.save(commit=False)
            business.owner = request.user
            try:
                business.save()
            except IntegrityError:
                form.add_error("name", "You already have a business registered with this name.")
                return render(request, "businesses/form.html", {"form": form, "is_edit": False})

            for svc in [s.strip() for s in form.cleaned_data.get("services_text", "").split(",") if s.strip()]:
                BusinessService.objects.get_or_create(business=business, name=svc)
            for alias in [a.strip() for a in form.cleaned_data.get("aliases_text", "").split(",") if a.strip()]:
                BrandAlias.objects.get_or_create(business=business, alias_name=alias)

            MonitoringSchedule.objects.get_or_create(business=business)
            request.session["selected_business_id"] = business.id
            messages.success(request, f"Business '{business.name}' created. Next, add competitors or generate GEO questions.")
            return redirect("businesses:detail", business_id=business.id)
    else:
        form = BusinessForm(initial={"contact_email": request.user.email})
    return render(request, "businesses/form.html", {"form": form, "is_edit": False})


@customer_required
def business_detail(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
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
def competitor_list(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    request.session["selected_business_id"] = business.id
    q = (request.GET.get("q") or "").strip()
    qs = business.competitors.all().order_by("name")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(location__icontains=q) | Q(normalized_domain__icontains=q))
    page_obj = Paginator(qs, 15).get_page(request.GET.get("page"))
    return render(
        request,
        "businesses/competitor_list.html",
        {"business": business, "page_obj": page_obj, "query": q},
    )


@customer_required
def competitor_create(request, business_id: int):
    business = get_tenant_business(request.user, business_id)
    if request.method == "POST":
        form = CompetitorForm(request.POST)
        if form.is_valid():
            comp = form.save(commit=False)
            comp.business = business
            try:
                comp.save()
            except IntegrityError:
                form.add_error("name", "This competitor is already configured for this business.")
                return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "is_edit": False})
            messages.success(request, f"Added competitor '{comp.name}'.")
            return redirect("businesses:competitors", business_id=business.id)
    else:
        form = CompetitorForm(initial={"category": business.category, "location": business.city})
    return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "is_edit": False})


@customer_required
def competitor_edit(request, business_id: int, competitor_id: int):
    business = get_tenant_business(request.user, business_id)
    comp = get_object_or_404(Competitor, pk=competitor_id, business=business)
    if request.method == "POST":
        form = CompetitorForm(request.POST, instance=comp)
        if form.is_valid():
            try:
                form.save()
            except IntegrityError:
                form.add_error("name", "Another competitor with this name already exists.")
                return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "competitor": comp, "is_edit": True})
            messages.success(request, f"Updated competitor '{comp.name}'.")
            return redirect("businesses:competitors", business_id=business.id)
    else:
        form = CompetitorForm(instance=comp)
    return render(request, "businesses/competitor_form.html", {"business": business, "form": form, "competitor": comp, "is_edit": True})


@customer_required
@require_POST
def competitor_delete(request, business_id: int, competitor_id: int):
    business = get_tenant_business(request.user, business_id)
    comp = get_object_or_404(Competitor, pk=competitor_id, business=business)
    name = comp.name
    comp.delete()
    messages.success(request, f"Removed competitor '{name}'.")
    return redirect("businesses:competitors", business_id=business.id)
