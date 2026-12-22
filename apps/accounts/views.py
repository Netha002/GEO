"""Account registration, role-aware login, logout, settings, and customer subscription view."""
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.accounts.forms import CustomerProfileForm, RegistrationForm, StyledLoginForm, UserAccountForm
from apps.accounts.models import CustomerProfile, User
from apps.accounts.permissions import customer_required
from apps.accounts.plans import get_current_subscription, get_monthly_execution_usage, get_usage_summary
from apps.subscriptions.models import CustomerSubscription, SubscriptionPayment


class AccountLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = StyledLoginForm
    redirect_authenticated_user = True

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
    if request.method == "POST":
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


@login_required
def settings_view(request):
    if request.user.role == User.ROLE_ADMIN:
        return redirect("admin_portal:settings")
    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        user_form = UserAccountForm(request.POST, instance=request.user)
        profile_form = CustomerProfileForm(request.POST, instance=profile)
        if user_form.is_valid() and profile_form.is_valid():
            user_form.save()
            profile_form.save()
            messages.success(request, "Account settings updated successfully.")
            return redirect("accounts:settings")
    else:
        user_form = UserAccountForm(instance=request.user)
        profile_form = CustomerProfileForm(instance=profile)

    return render(
        request,
        "accounts/settings.html",
        {
            "user_form": user_form,
            "profile_form": profile_form,
            "profile": profile,
            "usage_summary": get_usage_summary(request.user),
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
        },
    )
