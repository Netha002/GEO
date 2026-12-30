"""Account registration, role-aware login, logout, settings, and customer subscription view."""
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.accounts.forms import (
    AccessRequestForm,
    AccountActivationPasswordForm,
    CustomerProfileForm,
    RegistrationForm,
    StyledLoginForm,
    UserAccountForm,
)
from apps.accounts.models import (
    AccessRequest,
    AccountActivationToken,
    CustomerProfile,
    User,
    hash_activation_token,
)
from apps.accounts.permissions import customer_required
from apps.accounts.plans import get_current_subscription, get_monthly_execution_usage, get_usage_summary
from apps.monitoring.services.cost_tracking import get_customer_usage_dashboard_data
from apps.subscriptions.credit_services import get_customer_credit_dashboard_data
from apps.subscriptions.models import CustomerSubscription, SubscriptionPayment
from config.rate_limit import check_rate_limit, client_ip, peek_rate_limit, reset_rate_limit


class AccountLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = StyledLoginForm
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        ip = client_ip(request)
        username = (request.POST.get("username") or "").strip().lower()
        ok_ip, retry_ip = check_rate_limit("login_ip", ip, limit=30, window_seconds=900)
        ok_pw, retry_pw = peek_rate_limit("login_fail", f"{ip}:{username}", limit=10, window_seconds=900)
        if not ok_ip or not ok_pw:
            retry_after = max(retry_ip, retry_pw)
            mins = max(1, (retry_after + 59) // 60)
            messages.error(request, f"Too many sign-in attempts. Please wait about {mins} minute(s) and try again.")
            form = self.get_form()
            resp = self.render_to_response(self.get_context_data(form=form), status=429)
            resp["Retry-After"] = str(retry_after)
            return resp
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        ip = client_ip(self.request)
        username = (self.request.POST.get("username") or "").strip().lower()
        reset_rate_limit("login_fail", f"{ip}:{username}", window_seconds=900)
        return super().form_valid(form)

    def form_invalid(self, form):
        ip = client_ip(self.request)
        username = (self.request.POST.get("username") or "").strip().lower()
        check_rate_limit("login_fail", f"{ip}:{username}", limit=10, window_seconds=900)
        return super().form_invalid(form)

    def get_success_url(self):
        user = self.request.user
        next_url = self.get_redirect_url()
        if user.role == User.ROLE_ADMIN:
            if next_url and next_url.startswith("/admin-portal"):
                return next_url
            return reverse("admin_portal:dashboard")
        if next_url and not next_url.startswith("/admin-portal"):
            return next_url
        return reverse("dashboard:overview")


class AccountLogoutView(LogoutView):
    next_page = "accounts:login"


def register_view(request):
    if request.user.is_authenticated:
        return redirect("admin_portal:dashboard" if request.user.role == User.ROLE_ADMIN else "dashboard:overview")
    if not getattr(settings, "PUBLIC_REGISTRATION_ENABLED", False):
        return redirect("accounts:request_access")
    if request.method == "POST":
        ok_reg, retry_after = check_rate_limit("register_ip", client_ip(request), limit=10, window_seconds=3600)
        if not ok_reg:
            mins = max(1, (retry_after + 59) // 60)
            messages.error(request, f"Too many account registrations from this network. Please retry in about {mins} minute(s).")
            resp = render(request, "accounts/register.html", {"form": RegistrationForm(request.POST)}, status=429)
            resp["Retry-After"] = str(retry_after)
            return resp
        form = RegistrationForm(request.POST)
        if form.is_valid():
            user = form.save()
            # Public self-registration ALWAYS assigns the Customer role.
            user.role = User.ROLE_CUSTOMER
            user.is_staff = False
            user.is_superuser = False
            user.save(update_fields=["role", "is_staff", "is_superuser"])
            login(request, user)
            messages.success(request, "Welcome to GEO Intelligence Platform! Create your first business to begin.")
            return redirect("businesses:create")
    else:
        form = RegistrationForm()
    return render(request, "accounts/register.html", {"form": form})


def request_access_view(request):
    """Public Request Access form for Admin-reviewed onboarding & plan provisioning."""
    if request.user.is_authenticated:
        return redirect("admin_portal:dashboard" if request.user.role == User.ROLE_ADMIN else "dashboard:overview")

    submitted = False
    if request.method == "POST":
        ok_rl, retry_after = check_rate_limit("request_access_ip", client_ip(request), limit=10, window_seconds=3600)
        if not ok_rl:
            mins = max(1, (retry_after + 59) // 60)
            messages.error(request, f"Too many access requests from this network. Please retry in about {mins} minute(s).")
            resp = render(
                request,
                "accounts/request_access.html",
                {"form": AccessRequestForm(request.POST), "submitted": False},
                status=429,
            )
            resp["Retry-After"] = str(retry_after)
            return resp
        form = AccessRequestForm(request.POST)
        if form.is_valid():
            # Coalesce duplicate pending requests by email (no email enumeration)
            cleaned = form.cleaned_data
            norm_email = cleaned["email"].strip().lower()
            existing = AccessRequest.objects.filter(email__iexact=norm_email, status=AccessRequest.STATUS_PENDING).first()
            if existing is not None:
                for field_name in ("full_name", "business_name", "website_url", "industry_category", "city", "country", "phone_number", "notes"):
                    setattr(existing, field_name, cleaned.get(field_name, getattr(existing, field_name)))
                existing.email = norm_email
                existing.save()
            else:
                req_obj = form.save(commit=False)
                req_obj.email = norm_email
                req_obj.save()
            submitted = True
            return render(request, "accounts/request_access.html", {"form": AccessRequestForm(), "submitted": submitted})
    else:
        form = AccessRequestForm()
    return render(request, "accounts/request_access.html", {"form": form, "submitted": submitted})


def activate_account_view(request, token: str):
    """Single-use, expiring activation link where a provisioned customer sets their password.

    Subscription validity and AI Answer Credit grants begin strictly upon activation here.
    Sets `Referrer-Policy: no-referrer` and `Cache-Control: no-store` on all responses.
    """
    from datetime import timedelta
    from apps.subscriptions.services import assign_subscription, get_client_ip

    def _secure_render(template, ctx, status=200):
        resp = render(request, template, ctx, status=status)
        # Use same-origin (not no-referrer) so browsers send a valid Origin header on the CSRF POST
        # while still blocking token leakage to external CDN/third-party origins.
        resp["Referrer-Policy"] = "same-origin"
        resp["Cache-Control"] = "no-store"
        return resp

    token_hash = hash_activation_token(token)
    token_obj = (
        AccountActivationToken.objects.select_related("user", "access_request__assigned_plan", "access_request__reviewed_by")
        .filter(token_hash=token_hash)
        .first()
    )
    now = timezone.now()
    if token_obj is None:
        return _secure_render(
            "accounts/activate_account.html",
            {"token_error": "This activation link is invalid. Please request a new link from your administrator."},
            status=400,
        )
    if token_obj.consumed_at is not None:
        return _secure_render(
            "accounts/activate_account.html",
            {"token_error": "This activation link has already been used. Please sign in with your password."},
            status=400,
        )
    if token_obj.expires_at <= now:
        if token_obj.access_request_id and token_obj.access_request.status == AccessRequest.STATUS_APPROVED:
            AccessRequest.objects.filter(pk=token_obj.access_request_id).update(status=AccessRequest.STATUS_EXPIRED)
        return _secure_render(
            "accounts/activate_account.html",
            {"token_error": "This activation link has expired. Please ask your administrator to send a fresh activation link."},
            status=400,
        )

    user = token_obj.user
    if request.method == "POST":
        form = AccountActivationPasswordForm(user, request.POST)
        if form.is_valid():
            with transaction.atomic():
                locked = (
                    AccountActivationToken.objects.select_for_update(of=("self",))
                    .select_related("user", "access_request__assigned_plan", "access_request__reviewed_by")
                    .get(pk=token_obj.pk)
                )
                if locked.consumed_at is not None or locked.expires_at <= timezone.now():
                    return _secure_render(
                        "accounts/activate_account.html",
                        {"token_error": "This activation link is no longer valid. Please request a new link."},
                        status=400,
                    )
                form.user = locked.user
                form.save()
                locked.user.is_active = True
                locked.user.save(update_fields=["is_active"])
                locked.consumed_at = timezone.now()
                locked.save(update_fields=["consumed_at"])
                CustomerProfile.objects.get_or_create(user=locked.user)

                req_obj = locked.access_request
                if req_obj is not None:
                    req_obj.status = AccessRequest.STATUS_ACTIVATED
                    req_obj.save(update_fields=["status", "updated_at"])
                    if (
                        req_obj.assigned_plan is not None
                        and not CustomerSubscription.objects.filter(customer=locked.user, is_current=True).exists()
                    ):
                        cycle = (req_obj.billing_cycle or CustomerSubscription.CYCLE_MONTHLY).lower()
                        if cycle not in (CustomerSubscription.CYCLE_MONTHLY, CustomerSubscription.CYCLE_ANNUAL):
                            cycle = CustomerSubscription.CYCLE_MONTHLY
                        today = timezone.localdate()
                        expiry_date = today + timedelta(days=365 if cycle == CustomerSubscription.CYCLE_ANNUAL else 30)
                        plan = req_obj.assigned_plan
                        assign_subscription(
                            customer=locked.user,
                            plan=plan,
                            billing_cycle=cycle,
                            subscription_amount=plan.monthly_price if cycle == CustomerSubscription.CYCLE_MONTHLY else plan.annual_price,
                            start_date=today,
                            expiry_date=expiry_date,
                            payment_status=CustomerSubscription.PAY_PENDING,
                            payment_method=CustomerSubscription.METHOD_BANK_TRANSFER,
                            actor=req_obj.reviewed_by,
                            ip_address=get_client_ip(request),
                            admin_remarks=f"Activated from Access Request #{req_obj.id}",
                        )
            login(request, locked.user)
            messages.success(request, "Your account is active! Add your first business to start tracking AI visibility.")
            return redirect("businesses:create")
    else:
        form = AccountActivationPasswordForm(user)

    return _secure_render(
        "accounts/activate_account.html",
        {
            "form": form,
            "activation_user": user,
            "expires_at": token_obj.expires_at,
        },
    )


@login_required
def settings_view(request):
    if request.user.role == User.ROLE_ADMIN:
        return redirect("admin_portal:settings")
    if request.method == "POST":
        profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
        old_tz = profile.timezone_name
        user_form = UserAccountForm(request.POST, instance=request.user)
        profile_form = CustomerProfileForm(request.POST, instance=profile)
        if user_form.is_valid() and profile_form.is_valid():
            user_form.save()
            saved_profile = profile_form.save()
            if saved_profile.timezone_name and saved_profile.timezone_name != old_tz:
                from apps.monitoring.models import MonitoringSchedule

                now = timezone.now()
                # Update ALL schedules (including paused) so re-enabling uses the new timezone
                for sched in MonitoringSchedule.objects.filter(business__owner=request.user):
                    sched.schedule_timezone = saved_profile.timezone_name
                    if sched.is_enabled:
                        next_utc = sched.compute_next_run(now)
                        sched.next_run_at = next_utc
                        sched.run_hour_utc = next_utc.hour
                        sched.save(update_fields=["schedule_timezone", "next_run_at", "run_hour_utc", "updated_at"])
                    else:
                        sched.save(update_fields=["schedule_timezone", "updated_at"])
            messages.success(request, "Account settings updated successfully.")
            return redirect("accounts:settings")
    else:
        profile = getattr(request.user, "profile", None) or CustomerProfile(user=request.user)
        user_form = UserAccountForm(instance=request.user)
        profile_form = CustomerProfileForm(instance=profile)

    from apps.accounts.forms import COMMON_TIMEZONES

    return render(
        request,
        "accounts/settings.html",
        {
            "user_form": user_form,
            "profile_form": profile_form,
            "profile": profile,
            "usage_summary": get_usage_summary(request.user),
            "common_timezones": COMMON_TIMEZONES,
        },
    )


@customer_required
def subscription_view(request):
    """Read-only Customer Portal subscription, payment status, limits, usage, and history view."""
    current_sub = get_current_subscription(request.user, business=None)
    usage_summary = get_usage_summary(request.user, business=None)
    account_limits = usage_summary["limits"]

    current_business_subs = list(
        CustomerSubscription.objects.select_related("plan", "business")
        .filter(
            customer=request.user,
            scope=CustomerSubscription.SCOPE_BUSINESS,
            is_current=True,
        )
        .order_by("business__name", "business_name_snapshot", "-start_date", "-id")
    )
    active_business_sub_count = sum(1 for s in current_business_subs if s.is_effectively_active)
    business_subs_total_amount = sum(
        ((s.subscription_amount or Decimal("0.00")) for s in current_business_subs),
        Decimal("0.00"),
    )
    business_subs_total_paid = sum(
        (s.confirmed_amount_paid for s in current_business_subs),
        Decimal("0.00"),
    )
    business_subs_total_outstanding = sum(
        (s.outstanding_amount for s in current_business_subs),
        Decimal("0.00"),
    )

    businesses = list(request.user.businesses.all().order_by("name"))
    business_usages = []
    for biz in businesses:
        eff_sub = get_current_subscription(request.user, business=biz)
        eff_usage = get_usage_summary(request.user, business=biz)
        business_usages.append(
            {
                "business": biz,
                "subscription": eff_sub,
                "limits": eff_usage["limits"],
                "is_business_specific": eff_usage["limits"].scope == CustomerSubscription.SCOPE_BUSINESS,
                "active_questions": biz.geo_prompts.filter(is_active=True).count(),
                "total_questions": biz.geo_prompts.count(),
                "monthly_executions_used": eff_usage["monthly_executions_used"],
            }
        )

    sub_history = list(
        CustomerSubscription.objects.select_related("plan", "business")
        .filter(customer=request.user)
        .order_by("-is_current", "-start_date", "-id")
    )
    payments = list(
        SubscriptionPayment.objects.select_related("subscription", "subscription__business")
        .filter(customer=request.user)
        .order_by("-payment_date", "-id")[:30]
    )

    has_any_active_subscription = bool(
        account_limits.has_active_subscription or active_business_sub_count > 0
    )
    account_monthly_usage = get_monthly_execution_usage(request.user, business=None)

    return render(
        request,
        "accounts/subscription.html",
        {
            "current_sub": current_sub,
            "usage_summary": usage_summary,
            "current_business_subs": current_business_subs,
            "active_business_sub_count": active_business_sub_count,
            "has_any_active_subscription": has_any_active_subscription,
            "business_subs_total_amount": business_subs_total_amount,
            "business_subs_total_paid": business_subs_total_paid,
            "business_subs_total_outstanding": business_subs_total_outstanding,
            "account_monthly_usage": account_monthly_usage,
            "sub_history": sub_history,
            "payments": payments,
            "business_usages": business_usages,
            "credit_data": get_customer_credit_dashboard_data(request.user),
        },
    )


@customer_required
def ai_credits_view(request):
    """Tenant-isolated Customer Portal AI Answer Credits dashboard (ZERO internal USD/INR costs)."""
    from apps.monitoring.services.provider_availability import is_provider_admin_enabled

    credit_data = get_customer_credit_dashboard_data(request.user)
    show_openai = is_provider_admin_enabled("openai") or any(
        (b.get("openai_credits") or 0) > 0 for b in credit_data["business_rows"]
    )
    show_gemini = is_provider_admin_enabled("gemini") or any(
        (b.get("gemini_credits") or 0) > 0 for b in credit_data["business_rows"]
    )
    visible_providers = [
        p
        for p in credit_data["provider_breakdown"]
        if (p["provider"] == "openai" and show_openai)
        or (p["provider"] == "gemini" and show_gemini)
        or p["provider"] not in ("openai", "gemini")
        or (p.get("answers") or 0) > 0
        or (p.get("credits") or 0) > 0
    ]
    return render(
        request,
        "accounts/ai_credits.html",
        {
            "credits": credit_data,
            "show_openai": show_openai,
            "show_gemini": show_gemini,
            "visible_providers": visible_providers,
        },
    )


@customer_required
def ai_usage_view(request):
    """Redirect legacy Detailed Activity view to consolidated AI Answer Credits tab.

    Internal provider cost records (`APIUsageLog`) remain intact for Admin reporting.
    """
    return redirect("accounts:ai_credits")
