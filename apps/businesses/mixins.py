"""Strict tenant-isolation helpers for Business-scoped views."""
from __future__ import annotations

from typing import Optional
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse

from apps.businesses.models import Business


def get_tenant_business(user, business_id: Optional[int] = None) -> Business:
    """Return a Business guaranteed to belong to `user`, or raise 404."""
    qs = Business.objects.filter(owner=user)
    if business_id is not None:
        return get_object_or_404(qs, pk=business_id)
    business = qs.filter(is_active=True).first() or qs.first()
    if not business:
        raise Http404("No business found for this account.")
    return business


def resolve_validated_post_business(request, business_id: int) -> Business:
    """Verify URL `business_id` ownership and reject mismatched/tampered POST `business_id` values."""
    business = get_tenant_business(request.user, business_id)
    submitted_id = (request.POST.get("business_id") or "").strip()
    if submitted_id:
        if not submitted_id.isdigit() or int(submitted_id) != business.id:
            raise PermissionDenied("Submitted business does not match the target business.")
    return business


def build_business_selector_options(user, url_name: str) -> list[dict]:
    """Return the logged-in customer's businesses with server-generated switch URLs."""
    businesses = Business.objects.filter(owner=user).order_by("name", "id")
    return [
        {
            "id": biz.id,
            "name": biz.name,
            "city": biz.city,
            "category": biz.category,
            "is_active": biz.is_active,
            "url": reverse(url_name, args=[biz.id]),
        }
        for biz in businesses
    ]


def resolve_selected_business(request) -> Optional[Business]:
    """Resolve active business from query param ?business=<id>, session, or user's first business."""
    if not request.user.is_authenticated:
        return None
    qs = Business.objects.filter(owner=request.user)
    param_id = request.GET.get("business")
    if param_id and param_id.isdigit():
        biz = qs.filter(pk=int(param_id)).first()
        if biz:
            request.session["selected_business_id"] = biz.id
            return biz
    sess_id = request.session.get("selected_business_id")
    if sess_id:
        biz = qs.filter(pk=sess_id).first()
        if biz:
            return biz
    biz = qs.filter(is_active=True).first() or qs.first()
    if biz:
        request.session["selected_business_id"] = biz.id
    return biz
