"""Strict two-role access control decorators and helpers (Admin vs Customer only)."""
from __future__ import annotations

from functools import wraps
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import render

from apps.accounts.models import User


def is_admin_user(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "role", None) == User.ROLE_ADMIN
    )


def is_customer_user(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and getattr(user, "role", None) == User.ROLE_CUSTOMER
    )


def _render_forbidden(request, message: str):
    return render(
        request,
        "components/forbidden.html",
        {"error_message": message},
        status=403,
    )


def admin_required(view_func):
    """Restrict view strictly to authenticated active users with the Admin role."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not is_admin_user(request.user):
            return _render_forbidden(
                request,
                "Admin access is required for this section. Customer accounts cannot access the Admin Portal.",
            )
        return view_func(request, *args, **kwargs)

    return _wrapped


def customer_required(view_func):
    """Restrict view strictly to authenticated active users with the Customer role."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not is_customer_user(request.user):
            return _render_forbidden(
                request,
                "This workspace is restricted to Customer accounts. Please use the Admin Portal.",
            )
        return view_func(request, *args, **kwargs)

    return _wrapped
