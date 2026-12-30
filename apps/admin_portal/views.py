"""Dedicated SaaS Admin Portal views (strictly restricted to the Admin role).

All dashboard numbers, analytics charts, reports, and revenue calculations are queried
directly from stored database records (no hardcoded figures, no online payment gateway).
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, ProtectedError, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import AccessRequest, CustomerProfile, User
from apps.accounts.permissions import admin_required
from apps.accounts.plans import get_monthly_execution_usage
from apps.admin_portal.forms import (
    AdminCustomerCreateForm,
    AdminCustomerEditForm,
    AdminProfileSettingsForm,
    AssignSubscriptionForm,
    ChangeSubscriptionForm,
    RecordPaymentForm,
    SubscriptionPlanForm,
    UpdatePaymentStatusForm,
)
from apps.businesses.models import Business
from apps.monitoring.models import APIUsageLog, MonitoringRun, MonitoringSchedule, ProviderExecution
from apps.monitoring.services.cost_tracking import get_customer_usage_dashboard_data
from apps.subscriptions.credit_services import get_customer_credit_dashboard_data
from apps.subscriptions.models import (
    AdminAuditLog,
    CustomerSubscription,
    SubscriptionHistory,
    SubscriptionPayment,
    SubscriptionPlan,
)
from apps.subscriptions.services import (
    RECEIVED_PAYMENT_STATUSES,
    SubscriptionError,
    assign_subscription,
    change_subscription_plan,
    compute_collected_revenue,
    deactivate_subscription,
    get_client_ip,
    log_admin_action,
    record_manual_payment,
    sync_expired_subscriptions,
    update_payment_status,
)


def _safe_csv_cell(value) -> str:
    """Prevent spreadsheet formula injection in exported CSV files."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _month_keys(num_months: int = 6) -> list[date]:
    today = timezone.localdate().replace(day=1)
    months = []
    year, month = today.year, today.month
    for _ in range(num_months):
        months.append(date(year, month, 1))
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    months.reverse()
    return months


# ---------------------------------------------------------------------------
# 1. Admin Dashboard
# ---------------------------------------------------------------------------


@admin_required
def dashboard(request):
    today = timezone.localdate()

    customers_qs = User.objects.filter(role=User.ROLE_CUSTOMER)
    total_customers = customers_qs.count()
    active_customers = customers_qs.filter(is_active=True).count()
    inactive_customers = total_customers - active_customers
    total_businesses = Business.objects.count()

    active_subscriptions = CustomerSubscription.objects.filter(
        is_current=True, status=CustomerSubscription.STATUS_ACTIVE, expiry_date__gte=today
    ).count()
    expired_subscriptions = CustomerSubscription.objects.filter(
        Q(status=CustomerSubscription.STATUS_EXPIRED)
        | Q(status=CustomerSubscription.STATUS_ACTIVE, expiry_date__lt=today)
    ).count()
    pending_manual_payments = SubscriptionPayment.objects.filter(
        is_received=False,
        status__in=[CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE],
    ).count()

    total_executions = ProviderExecution.objects.count()
    failed_executions_total = ProviderExecution.objects.filter(
        status__in=[
            ProviderExecution.STATUS_FAILED,
            ProviderExecution.STATUS_RATE_LIMITED,
            ProviderExecution.STATUS_TIMEOUT,
        ]
    ).count()
    openai_usage = APIUsageLog.objects.filter(platform="openai").aggregate(
        calls=Count("id"), tokens=Sum("total_tokens")
    )
    gemini_usage = APIUsageLog.objects.filter(platform="gemini").aggregate(
        calls=Count("id"), tokens=Sum("total_tokens")
    )
    collected_revenue_total = compute_collected_revenue()

    # Trends (last 6 months, DB-backed)
    months = _month_keys(6)
    month_labels = [m.strftime("%b %Y") for m in months]
    window_start = months[0]

    reg_by_month = {
        row["month"].date() if isinstance(row["month"], datetime) else row["month"]: row["cnt"]
        for row in customers_qs.filter(date_joined__date__gte=window_start)
        .annotate(month=TruncMonth("date_joined"))
        .values("month")
        .annotate(cnt=Count("id"))
    }
    rev_by_month = {
        row["month"].date() if isinstance(row["month"], datetime) else row["month"]: float(row["total"] or 0)
        for row in SubscriptionPayment.objects.filter(
            is_received=True,
            status__in=list(RECEIVED_PAYMENT_STATUSES),
            payment_date__gte=window_start,
        )
        .annotate(month=TruncMonth("payment_date"))
        .values("month")
        .annotate(total=Sum("amount"))
    }
    exec_by_month = defaultdict(lambda: {"total": 0, "failed": 0})
    for row in (
        ProviderExecution.objects.filter(created_at__date__gte=window_start)
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(
            total=Count("id"),
            failed=Count(
                "id",
                filter=Q(
                    status__in=[
                        ProviderExecution.STATUS_FAILED,
                        ProviderExecution.STATUS_RATE_LIMITED,
                        ProviderExecution.STATUS_TIMEOUT,
                    ]
                ),
            ),
        )
    ):
        mk = row["month"].date() if isinstance(row["month"], datetime) else row["month"]
        exec_by_month[mk] = {"total": row["total"], "failed": row["failed"]}

    sub_dist = list(
        CustomerSubscription.objects.values("status").annotate(cnt=Count("id")).order_by("status")
    )
    plan_dist = list(
        CustomerSubscription.objects.filter(is_current=True)
        .values("plan_name_snapshot")
        .annotate(cnt=Count("id"))
        .order_by("-cnt")
    )

    chart_payload = {
        "months": month_labels,
        "registrations": [reg_by_month.get(m, 0) for m in months],
        "revenue": [rev_by_month.get(m, 0.0) for m in months],
        "executions_total": [exec_by_month[m]["total"] for m in months],
        "executions_failed": [exec_by_month[m]["failed"] for m in months],
        "sub_dist_labels": [row["status"].replace("_", " ").title() for row in sub_dist],
        "sub_dist_values": [row["cnt"] for row in sub_dist],
        "plan_dist_labels": [row["plan_name_snapshot"] for row in plan_dist],
        "plan_dist_values": [row["cnt"] for row in plan_dist],
    }

    recent_audit_logs = AdminAuditLog.objects.select_related("actor")[:8]
    recent_failed_runs = (
        MonitoringRun.objects.select_related("business__owner")
        .filter(status__in=[MonitoringRun.STATUS_FAILED, MonitoringRun.STATUS_PARTIAL])
        .order_by("-started_at")[:6]
    )

    return render(
        request,
        "admin_portal/dashboard.html",
        {
            "kpis": {
                "total_customers": total_customers,
                "active_customers": active_customers,
                "inactive_customers": inactive_customers,
                "total_businesses": total_businesses,
                "active_subscriptions": active_subscriptions,
                "expired_subscriptions": expired_subscriptions,
                "pending_manual_payments": pending_manual_payments,
                "total_executions": total_executions,
                "failed_executions_total": failed_executions_total,
                "openai_calls": openai_usage["calls"] or 0,
                "openai_tokens": openai_usage["tokens"] or 0,
                "gemini_calls": gemini_usage["calls"] or 0,
                "gemini_tokens": gemini_usage["tokens"] or 0,
                "collected_revenue_total": collected_revenue_total,
            },
            "chart_payload": chart_payload,
            "recent_audit_logs": recent_audit_logs,
            "recent_failed_runs": recent_failed_runs,
        },
    )


# ---------------------------------------------------------------------------
# 2. Customer Management
# ---------------------------------------------------------------------------


@admin_required
def customer_list(request):
    q = (request.GET.get("q") or "").strip()
    plan_filter = (request.GET.get("plan") or "").strip()
    status_filter = (request.GET.get("status") or "").strip()
    payment_filter = (request.GET.get("payment_status") or "").strip()

    qs = (
        User.objects.filter(role=User.ROLE_CUSTOMER)
        .select_related("profile")
        .annotate(businesses_count=Count("businesses", distinct=True))
        .order_by("-date_joined", "-id")
    )
    if q:
        qs = qs.filter(
            Q(username__icontains=q)
            | Q(email__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(profile__company_name__icontains=q)
            | Q(profile__phone_number__icontains=q)
        )
    if status_filter == "active":
        qs = qs.filter(is_active=True)
    elif status_filter == "inactive":
        qs = qs.filter(is_active=False)
    if plan_filter:
        qs = qs.filter(subscriptions__is_current=True, subscriptions__plan_code_snapshot=plan_filter).distinct()
    if payment_filter:
        qs = qs.filter(subscriptions__is_current=True, subscriptions__payment_status=payment_filter).distinct()

    page_obj = Paginator(qs, 15).get_page(request.GET.get("page"))
    user_ids = [u.id for u in page_obj.object_list]
    current_subs = {
        s.customer_id: s
        for s in CustomerSubscription.objects.filter(
            customer_id__in=user_ids,
            is_current=True,
            scope=CustomerSubscription.SCOPE_ACCOUNT,
            business__isnull=True,
        ).select_related("plan")
    }
    business_sub_counts = {
        row["customer_id"]: row["cnt"]
        for row in CustomerSubscription.objects.filter(
            customer_id__in=user_ids,
            is_current=True,
            scope=CustomerSubscription.SCOPE_BUSINESS,
            business__isnull=False,
        )
        .values("customer_id")
        .annotate(cnt=Count("id"))
    }
    for cust in page_obj.object_list:
        cust.current_subscription = current_subs.get(cust.id)
        cust.business_subscription_count = business_sub_counts.get(cust.id, 0)

    plans = SubscriptionPlan.objects.all().order_by("display_order", "name")
    return render(
        request,
        "admin_portal/customers.html",
        {
            "page_obj": page_obj,
            "query": q,
            "plan_filter": plan_filter,
            "status_filter": status_filter,
            "payment_filter": payment_filter,
            "plans": plans,
            "payment_choices": CustomerSubscription.PAYMENT_STATUS_CHOICES,
        },
    )


@admin_required
def customer_create(request):
    if request.method == "POST":
        form = AdminCustomerCreateForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            user = User.objects.create_user(
                username=data["username"].strip(),
                email=data["email"],
                password=data["password"],
                first_name=data["first_name"].strip(),
                last_name=data.get("last_name", "").strip(),
                role=User.ROLE_CUSTOMER,
                is_staff=False,
                is_superuser=False,
            )
            profile, _ = CustomerProfile.objects.get_or_create(user=user)
            profile.company_name = data.get("company_name", "").strip()
            profile.phone_number = data.get("phone_number", "").strip()
            profile.job_title = data.get("job_title", "").strip()
            profile.save()
            log_admin_action(
                actor=request.user,
                action="customer.created",
                target_type="User",
                target_id=user.id,
                target_label=user.email,
                new_values={"username": user.username, "email": user.email, "role": user.role},
                ip_address=get_client_ip(request),
            )
            messages.success(request, f"Customer account '{user.display_name}' created.")
            return redirect("admin_portal:customer_detail", user_id=user.id)
    else:
        form = AdminCustomerCreateForm()
    return render(request, "admin_portal/customer_form.html", {"form": form, "is_edit": False})


@admin_required
def customer_detail(request, user_id: int):
    customer = get_object_or_404(User.objects.select_related("profile"), pk=user_id, role=User.ROLE_CUSTOMER)
    profile = getattr(customer, "profile", None) or CustomerProfile(user=customer)
    businesses = list(
        customer.businesses.annotate(
            active_prompts=Count("geo_prompts", filter=Q(geo_prompts__is_active=True), distinct=True),
            runs_count=Count("monitoring_runs", distinct=True),
        ).order_by("name")
    )
    subscriptions = list(
        customer.subscriptions.select_related("plan", "business", "assigned_by")
        .order_by("-is_current", "-start_date", "-id")
    )
    current_sub = next(
        (
            s
            for s in subscriptions
            if s.is_current
            and s.scope == CustomerSubscription.SCOPE_ACCOUNT
            and s.business_id is None
        ),
        None,
    )
    business_subs = [
        s
        for s in subscriptions
        if s.is_current
        and s.scope == CustomerSubscription.SCOPE_BUSINESS
        and s.business_id is not None
    ]
    payments = list(
        customer.subscription_payments.select_related("subscription", "recorded_by")
        .order_by("-payment_date", "-id")[:30]
    )
    monthly_usage = get_monthly_execution_usage(customer)
    total_executions = ProviderExecution.objects.filter(monitoring_run__business__owner=customer).count()
    recent_runs = (
        MonitoringRun.objects.filter(business__owner=customer)
        .select_related("business")
        .order_by("-started_at")[:10]
    )

    return render(
        request,
        "admin_portal/customer_detail.html",
        {
            "customer": customer,
            "profile": profile,
            "businesses": businesses,
            "subscriptions": subscriptions,
            "current_sub": current_sub,
            "business_subs": business_subs,
            "payments": payments,
            "monthly_usage": monthly_usage,
            "total_executions": total_executions,
            "recent_runs": recent_runs,
            "ai_usage_data": get_customer_usage_dashboard_data(customer),
            "credit_data": get_customer_credit_dashboard_data(customer),
        },
    )


@admin_required
def customer_edit(request, user_id: int):
    customer = get_object_or_404(User.objects.select_related("profile"), pk=user_id, role=User.ROLE_CUSTOMER)
    profile, _ = CustomerProfile.objects.get_or_create(user=customer)
    if request.method == "POST":
        form = AdminCustomerEditForm(request.POST, customer=customer)
        if form.is_valid():
            prev = {
                "email": customer.email,
                "first_name": customer.first_name,
                "last_name": customer.last_name,
                "company_name": profile.company_name,
                "phone_number": profile.phone_number,
            }
            d = form.cleaned_data
            customer.first_name = d["first_name"].strip()
            customer.last_name = d.get("last_name", "").strip()
            customer.email = d["email"]
            customer.save(update_fields=["first_name", "last_name", "email"])
            profile.company_name = d.get("company_name", "").strip()
            profile.job_title = d.get("job_title", "").strip()
            profile.phone_number = d.get("phone_number", "").strip()
            profile.timezone_name = d.get("timezone_name", "Asia/Kolkata").strip()
            profile.receive_monthly_reports = bool(d.get("receive_monthly_reports"))
            profile.save()
            log_admin_action(
                actor=request.user,
                action="customer.updated",
                target_type="User",
                target_id=customer.id,
                target_label=customer.email,
                previous_values=prev,
                new_values={
                    "email": customer.email,
                    "first_name": customer.first_name,
                    "last_name": customer.last_name,
                    "company_name": profile.company_name,
                    "phone_number": profile.phone_number,
                },
                ip_address=get_client_ip(request),
            )
            messages.success(request, "Customer details updated.")
            return redirect("admin_portal:customer_detail", user_id=customer.id)
    else:
        form = AdminCustomerEditForm(
            customer=customer,
            initial={
                "first_name": customer.first_name,
                "last_name": customer.last_name,
                "email": customer.email,
                "company_name": profile.company_name,
                "job_title": profile.job_title,
                "phone_number": profile.phone_number,
                "timezone_name": profile.timezone_name,
                "receive_monthly_reports": profile.receive_monthly_reports,
            },
        )
    return render(request, "admin_portal/customer_form.html", {"form": form, "customer": customer, "is_edit": True})


@admin_required
@require_POST
def customer_toggle_status(request, user_id: int):
    customer = get_object_or_404(User, pk=user_id, role=User.ROLE_CUSTOMER)
    prev_active = customer.is_active
    customer.is_active = not customer.is_active
    customer.save(update_fields=["is_active"])
    action = "customer.activated" if customer.is_active else "customer.deactivated"
    log_admin_action(
        actor=request.user,
        action=action,
        target_type="User",
        target_id=customer.id,
        target_label=customer.email,
        previous_values={"is_active": prev_active},
        new_values={"is_active": customer.is_active},
        ip_address=get_client_ip(request),
    )
    messages.success(
        request,
        f"Customer '{customer.display_name}' is now {'active' if customer.is_active else 'inactive'}.",
    )
    return redirect("admin_portal:customer_detail", user_id=customer.id)


# ---------------------------------------------------------------------------
# 3. Subscription Plan Management
# ---------------------------------------------------------------------------


@admin_required
def plan_list(request):
    plans = SubscriptionPlan.objects.annotate(
        total_subscriptions=Count("subscriptions", distinct=True),
        active_subscriptions=Count(
            "subscriptions",
            filter=Q(subscriptions__is_current=True, subscriptions__status=CustomerSubscription.STATUS_ACTIVE),
            distinct=True,
        ),
    ).order_by("display_order", "monthly_price", "name")
    return render(request, "admin_portal/plans.html", {"plans": plans})


@admin_required
def plan_create(request):
    if request.method == "POST":
        form = SubscriptionPlanForm(request.POST)
        if form.is_valid():
            plan = form.save()
            log_admin_action(
                actor=request.user,
                action="plan.created",
                target_type="SubscriptionPlan",
                target_id=plan.id,
                target_label=plan.name,
                new_values=plan.to_limits_snapshot(),
                ip_address=get_client_ip(request),
            )
            messages.success(request, f"Subscription plan '{plan.name}' created.")
            return redirect("admin_portal:plans")
    else:
        form = SubscriptionPlanForm()
    return render(request, "admin_portal/plan_form.html", {"form": form, "is_edit": False})


@admin_required
def plan_edit(request, plan_id: int):
    plan = get_object_or_404(SubscriptionPlan, pk=plan_id)
    if request.method == "POST":
        prev = plan.to_limits_snapshot()
        form = SubscriptionPlanForm(request.POST, instance=plan)
        if form.is_valid():
            updated = form.save()
            log_admin_action(
                actor=request.user,
                action="plan.updated",
                target_type="SubscriptionPlan",
                target_id=updated.id,
                target_label=updated.name,
                previous_values=prev,
                new_values=updated.to_limits_snapshot(),
                ip_address=get_client_ip(request),
            )
            messages.success(
                request,
                f"Plan '{updated.name}' updated. Existing subscriptions keep their historical snapshots.",
            )
            return redirect("admin_portal:plans")
    else:
        form = SubscriptionPlanForm(instance=plan)
    return render(request, "admin_portal/plan_form.html", {"form": form, "plan": plan, "is_edit": True})


@admin_required
@require_POST
def plan_toggle(request, plan_id: int):
    plan = get_object_or_404(SubscriptionPlan, pk=plan_id)
    prev = plan.is_active
    plan.is_active = not plan.is_active
    plan.save(update_fields=["is_active", "updated_at"])
    log_admin_action(
        actor=request.user,
        action="plan.activated" if plan.is_active else "plan.deactivated",
        target_type="SubscriptionPlan",
        target_id=plan.id,
        target_label=plan.name,
        previous_values={"is_active": prev},
        new_values={"is_active": plan.is_active},
        ip_address=get_client_ip(request),
    )
    messages.success(request, f"Plan '{plan.name}' is now {'active' if plan.is_active else 'inactive'}.")
    return redirect("admin_portal:plans")


@admin_required
@require_POST
def plan_delete(request, plan_id: int):
    plan = get_object_or_404(SubscriptionPlan, pk=plan_id)
    if plan.subscriptions.exists():
        messages.error(
            request,
            f"Cannot delete plan '{plan.name}' because existing customer subscriptions reference it. Deactivate it instead.",
        )
        return redirect("admin_portal:plans")
    name = plan.name
    try:
        plan.delete()
        log_admin_action(
            actor=request.user,
            action="plan.deleted",
            target_type="SubscriptionPlan",
            target_id=plan_id,
            target_label=name,
            ip_address=get_client_ip(request),
        )
        messages.success(request, f"Deleted unused plan '{name}'.")
    except ProtectedError as exc:
        messages.error(request, str(exc))
    return redirect("admin_portal:plans")


# ---------------------------------------------------------------------------
# 4. Manual Subscription Assignment & Lifecycle
# ---------------------------------------------------------------------------


@admin_required
def subscription_list(request):
    q = (request.GET.get("q") or "").strip()
    status_filter = (request.GET.get("status") or "").strip()
    payment_filter = (request.GET.get("payment_status") or "").strip()
    plan_filter = (request.GET.get("plan") or "").strip()

    qs = CustomerSubscription.objects.select_related("customer", "plan", "business", "assigned_by")
    if q:
        qs = qs.filter(
            Q(customer__email__icontains=q)
            | Q(customer__first_name__icontains=q)
            | Q(customer__username__icontains=q)
            | Q(plan_name_snapshot__icontains=q)
            | Q(reference_number__icontains=q)
        )
    if status_filter:
        qs = qs.filter(status=status_filter)
    if payment_filter:
        qs = qs.filter(payment_status=payment_filter)
    if plan_filter:
        qs = qs.filter(plan_code_snapshot=plan_filter)

    page_obj = Paginator(qs.order_by("-is_current", "-start_date", "-id"), 15).get_page(request.GET.get("page"))
    plans = SubscriptionPlan.objects.all().order_by("display_order", "name")
    return render(
        request,
        "admin_portal/subscriptions.html",
        {
            "page_obj": page_obj,
            "query": q,
            "status_filter": status_filter,
            "payment_filter": payment_filter,
            "plan_filter": plan_filter,
            "plans": plans,
            "status_choices": CustomerSubscription.STATUS_CHOICES,
            "payment_choices": CustomerSubscription.PAYMENT_STATUS_CHOICES,
        },
    )


@admin_required
def subscription_assign(request):
    initial = {}
    cust_param = request.GET.get("customer")
    if cust_param and cust_param.isdigit():
        initial["customer"] = int(cust_param)

    if request.method == "POST":
        form = AssignSubscriptionForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                sub = assign_subscription(
                    customer=d["customer"],
                    business=d.get("business"),
                    plan=d["plan"],
                    billing_cycle=d["billing_cycle"],
                    subscription_amount=d["subscription_amount"],
                    start_date=d["start_date"],
                    expiry_date=d["expiry_date"],
                    payment_status=d["payment_status"],
                    payment_method=d["payment_method"],
                    reference_number=d.get("reference_number", ""),
                    admin_remarks=d.get("admin_remarks", ""),
                    initial_payment_amount=d.get("initial_payment_amount"),
                    initial_payment_received=bool(d.get("initial_payment_received")),
                    actor=request.user,
                    ip_address=get_client_ip(request),
                )
                messages.success(
                    request,
                    f"Assigned '{sub.plan_name_snapshot}' to {sub.customer.display_name}.",
                )
                return redirect("admin_portal:subscription_detail", subscription_id=sub.id)
            except SubscriptionError as exc:
                messages.error(request, str(exc))
    else:
        form = AssignSubscriptionForm(initial=initial)

    return render(request, "admin_portal/subscription_assign.html", {"form": form})


@admin_required
def subscription_detail(request, subscription_id: int):
    sub = get_object_or_404(
        CustomerSubscription.objects.select_related("customer", "plan", "business", "assigned_by"),
        pk=subscription_id,
    )
    payments = list(sub.payments.select_related("recorded_by").order_by("-payment_date", "-id"))
    history = list(sub.history_entries.select_related("changed_by").order_by("-changed_at", "-id"))
    return render(
        request,
        "admin_portal/subscription_detail.html",
        {
            "sub": sub,
            "payments": payments,
            "history": history,
        },
    )


@admin_required
def subscription_change(request, subscription_id: int):
    current_sub = get_object_or_404(
        CustomerSubscription.objects.select_related("customer", "plan", "business"),
        pk=subscription_id,
    )
    if request.method == "POST":
        form = ChangeSubscriptionForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                new_sub = change_subscription_plan(
                    current_subscription=current_sub,
                    new_plan=d["plan"],
                    billing_cycle=d["billing_cycle"],
                    subscription_amount=d["subscription_amount"],
                    start_date=d["start_date"],
                    expiry_date=d["expiry_date"],
                    payment_status=d["payment_status"],
                    payment_method=d["payment_method"],
                    reference_number=d.get("reference_number", ""),
                    admin_remarks=d.get("admin_remarks", ""),
                    initial_payment_amount=d.get("initial_payment_amount"),
                    initial_payment_received=bool(d.get("initial_payment_received")),
                    actor=request.user,
                    ip_address=get_client_ip(request),
                )
                messages.success(
                    request,
                    f"Subscription updated to '{new_sub.plan_name_snapshot}'. Previous subscription and payment history preserved.",
                )
                return redirect("admin_portal:subscription_detail", subscription_id=new_sub.id)
            except SubscriptionError as exc:
                messages.error(request, str(exc))
    else:
        today = timezone.localdate()
        form = ChangeSubscriptionForm(
            initial={
                "plan": current_sub.plan_id,
                "billing_cycle": current_sub.billing_cycle,
                "subscription_amount": current_sub.subscription_amount,
                "start_date": max(today, current_sub.expiry_date + timedelta(days=1)) if current_sub.expiry_date >= today else today,
                "expiry_date": (max(today, current_sub.expiry_date + timedelta(days=1)) if current_sub.expiry_date >= today else today) + timedelta(days=30),
                "payment_status": CustomerSubscription.PAY_PENDING,
                "payment_method": current_sub.payment_method,
            }
        )
    return render(
        request,
        "admin_portal/subscription_change.html",
        {"form": form, "current_sub": current_sub},
    )


@admin_required
@require_POST
def subscription_deactivate(request, subscription_id: int):
    sub = get_object_or_404(CustomerSubscription, pk=subscription_id)
    reason = (request.POST.get("reason") or "").strip()
    deactivate_subscription(
        subscription=sub,
        reason=reason,
        actor=request.user,
        ip_address=get_client_ip(request),
    )
    messages.success(request, f"Subscription #{sub.id} deactivated.")
    return redirect("admin_portal:subscription_detail", subscription_id=sub.id)


# ---------------------------------------------------------------------------
# 5. Manual Payment Management
# ---------------------------------------------------------------------------


@admin_required
def payment_list(request):
    q = (request.GET.get("q") or "").strip()
    status_filter = (request.GET.get("status") or "").strip()
    method_filter = (request.GET.get("method") or "").strip()
    date_from = _parse_date(request.GET.get("date_from", ""))
    date_to = _parse_date(request.GET.get("date_to", ""))

    qs = SubscriptionPayment.objects.select_related("customer", "subscription", "recorded_by")
    if q:
        qs = qs.filter(
            Q(customer__email__icontains=q)
            | Q(customer__first_name__icontains=q)
            | Q(reference_number__icontains=q)
            | Q(subscription__plan_name_snapshot__icontains=q)
        )
    if status_filter:
        qs = qs.filter(status=status_filter)
    if method_filter:
        qs = qs.filter(payment_method=method_filter)
    if date_from:
        qs = qs.filter(payment_date__gte=date_from)
    if date_to:
        qs = qs.filter(payment_date__lte=date_to)

    collected_total = compute_collected_revenue(qs)
    outstanding_total = sum(
        (s.outstanding_amount for s in CustomerSubscription.objects.exclude(payment_status=CustomerSubscription.PAY_CANCELLED)),
        Decimal("0.00"),
    )
    page_obj = Paginator(qs.order_by("-payment_date", "-id"), 20).get_page(request.GET.get("page"))

    return render(
        request,
        "admin_portal/payments.html",
        {
            "page_obj": page_obj,
            "query": q,
            "status_filter": status_filter,
            "method_filter": method_filter,
            "date_from": request.GET.get("date_from", ""),
            "date_to": request.GET.get("date_to", ""),
            "collected_total": collected_total,
            "outstanding_total": outstanding_total,
            "status_choices": CustomerSubscription.PAYMENT_STATUS_CHOICES,
            "method_choices": CustomerSubscription.PAYMENT_METHOD_CHOICES,
        },
    )


@admin_required
def payment_record(request):
    initial = {}
    sub_param = request.GET.get("subscription")
    if sub_param and sub_param.isdigit():
        sub_obj = CustomerSubscription.objects.filter(pk=int(sub_param)).first()
        if sub_obj:
            initial["subscription"] = sub_obj.id
            if sub_obj.outstanding_amount > 0:
                initial["amount"] = sub_obj.outstanding_amount
            initial["payment_method"] = sub_obj.payment_method

    if request.method == "POST":
        form = RecordPaymentForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                payment = record_manual_payment(
                    subscription=d["subscription"],
                    amount=d["amount"],
                    payment_date=d["payment_date"],
                    payment_method=d["payment_method"],
                    status=d["status"],
                    is_received=bool(d.get("is_received")),
                    reference_number=d.get("reference_number", ""),
                    remarks=d.get("remarks", ""),
                    actor=request.user,
                    ip_address=get_client_ip(request),
                )
                messages.success(request, f"Recorded manual payment #{payment.id} ({payment.amount}).")
                return redirect("admin_portal:subscription_detail", subscription_id=payment.subscription_id)
            except SubscriptionError as exc:
                messages.error(request, str(exc))
    else:
        form = RecordPaymentForm(initial=initial)

    return render(request, "admin_portal/payment_form.html", {"form": form})


@admin_required
def payment_update(request, payment_id: int):
    payment = get_object_or_404(
        SubscriptionPayment.objects.select_related("customer", "subscription", "recorded_by"),
        pk=payment_id,
    )
    if request.method == "POST":
        form = UpdatePaymentStatusForm(request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                update_payment_status(
                    payment=payment,
                    new_status=d["status"],
                    new_is_received=bool(d.get("is_received")),
                    reference_number=d.get("reference_number", ""),
                    remarks=d.get("remarks", ""),
                    actor=request.user,
                    ip_address=get_client_ip(request),
                )
                messages.success(request, f"Payment #{payment.id} updated and logged in payment history.")
                return redirect("admin_portal:payment_update", payment_id=payment.id)
            except SubscriptionError as exc:
                form.add_error(None, str(exc))
                messages.error(request, str(exc))
    else:
        form = UpdatePaymentStatusForm(
            initial={
                "status": payment.status,
                "is_received": payment.is_received,
                "reference_number": payment.reference_number,
                "remarks": payment.remarks,
            }
        )
    history = list(payment.history_entries.select_related("changed_by").order_by("-changed_at", "-id"))
    return render(
        request,
        "admin_portal/payment_detail.html",
        {"payment": payment, "form": form, "history": history},
    )


# ---------------------------------------------------------------------------
# 6. Admin Monitoring Oversight (strictly read-only, no secrets exposed)
# ---------------------------------------------------------------------------


@admin_required
def monitoring_oversight(request):
    status_filter = (request.GET.get("status") or "").strip()
    platform_filter = (request.GET.get("platform") or "").strip()
    q = (request.GET.get("q") or "").strip()

    runs_qs = MonitoringRun.objects.select_related("business__owner").order_by("-started_at")
    if status_filter:
        runs_qs = runs_qs.filter(status=status_filter)
    if q:
        runs_qs = runs_qs.filter(
            Q(business__name__icontains=q)
            | Q(business__owner__email__icontains=q)
            | Q(business__owner__first_name__icontains=q)
        )
    if platform_filter:
        runs_qs = runs_qs.filter(executions__platform=platform_filter).distinct()

    exec_summary = {
        "openai_success": ProviderExecution.objects.filter(platform="openai", status=ProviderExecution.STATUS_SUCCESS).count(),
        "openai_failed": ProviderExecution.objects.filter(
            platform="openai",
            status__in=[ProviderExecution.STATUS_FAILED, ProviderExecution.STATUS_RATE_LIMITED, ProviderExecution.STATUS_TIMEOUT],
        ).count(),
        "gemini_success": ProviderExecution.objects.filter(platform="gemini", status=ProviderExecution.STATUS_SUCCESS).count(),
        "gemini_failed": ProviderExecution.objects.filter(
            platform="gemini",
            status__in=[ProviderExecution.STATUS_FAILED, ProviderExecution.STATUS_RATE_LIMITED, ProviderExecution.STATUS_TIMEOUT],
        ).count(),
        "openai_tokens": APIUsageLog.objects.filter(platform="openai").aggregate(t=Sum("total_tokens"))["t"] or 0,
        "gemini_tokens": APIUsageLog.objects.filter(platform="gemini").aggregate(t=Sum("total_tokens"))["t"] or 0,
    }

    schedules = MonitoringSchedule.objects.select_related("business__owner").order_by("next_run_at")[:30]
    page_obj = Paginator(runs_qs, 20).get_page(request.GET.get("page"))

    return render(
        request,
        "admin_portal/monitoring.html",
        {
            "page_obj": page_obj,
            "exec_summary": exec_summary,
            "schedules": schedules,
            "query": q,
            "status_filter": status_filter,
            "platform_filter": platform_filter,
            "status_choices": MonitoringRun.STATUS_CHOICES,
        },
    )


@admin_required
def monitoring_run_detail(request, run_id: int):
    run = get_object_or_404(
        MonitoringRun.objects.select_related("business__owner", "prompt_set_version"),
        pk=run_id,
    )
    executions = run.executions.order_by("id")
    usage_logs = run.api_usage_logs.order_by("-logged_at")[:50]
    return render(
        request,
        "admin_portal/monitoring_run_detail.html",
        {"run": run, "executions": executions, "usage_logs": usage_logs},
    )


# ---------------------------------------------------------------------------
# 7. Admin Reports & Safe CSV Export
# ---------------------------------------------------------------------------


def _build_report_data(report_type: str, date_from: date | None, date_to: date | None) -> tuple[list[str], list[list]]:
    today = timezone.localdate()

    if report_type == "registrations":
        qs = User.objects.filter(role=User.ROLE_CUSTOMER).select_related("profile").order_by("-date_joined")
        if date_from:
            qs = qs.filter(date_joined__date__gte=date_from)
        if date_to:
            qs = qs.filter(date_joined__date__lte=date_to)
        return (
            ["ID", "Name", "Email", "Phone", "Company", "Active", "Joined Date"],
            [
                [u.id, u.display_name, u.email, u.profile.phone_number, u.profile.company_name, u.is_active, u.date_joined.strftime("%Y-%m-%d")]
                for u in qs
            ],
        )

    if report_type == "active_subscriptions":
        qs = CustomerSubscription.objects.filter(
            is_current=True, status=CustomerSubscription.STATUS_ACTIVE, expiry_date__gte=today
        ).select_related("customer", "plan")
        return (
            ["ID", "Customer", "Email", "Plan", "Cycle", "Amount", "Paid", "Outstanding", "Start", "Expiry", "Payment Status"],
            [
                [s.id, s.customer.display_name, s.customer.email, s.plan_name_snapshot, s.billing_cycle, s.subscription_amount, s.confirmed_amount_paid, s.outstanding_amount, s.start_date, s.expiry_date, s.payment_status]
                for s in qs
            ],
        )

    if report_type == "expiring_subscriptions":
        horizon = date_to or (today + timedelta(days=30))
        start = date_from or today
        qs = CustomerSubscription.objects.filter(
            is_current=True, status=CustomerSubscription.STATUS_ACTIVE, expiry_date__gte=start, expiry_date__lte=horizon
        ).select_related("customer")
        return (
            ["ID", "Customer", "Email", "Plan", "Expiry Date", "Outstanding", "Payment Status"],
            [
                [s.id, s.customer.display_name, s.customer.email, s.plan_name_snapshot, s.expiry_date, s.outstanding_amount, s.payment_status]
                for s in qs
            ],
        )

    if report_type == "revenue":
        qs = SubscriptionPayment.objects.filter(is_received=True).exclude(
            status=CustomerSubscription.PAY_CANCELLED
        ).select_related("customer", "subscription")
        if date_from:
            qs = qs.filter(payment_date__gte=date_from)
        if date_to:
            qs = qs.filter(payment_date__lte=date_to)
        return (
            ["Payment ID", "Date", "Customer", "Plan", "Method", "Reference", "Status", "Amount Received"],
            [
                [p.id, p.payment_date, p.customer.email, p.subscription.plan_name_snapshot, p.get_payment_method_display(), p.reference_number, p.status, p.amount]
                for p in qs.order_by("-payment_date")
            ],
        )

    if report_type == "outstanding":
        rows = []
        for s in CustomerSubscription.objects.select_related("customer").exclude(
            payment_status=CustomerSubscription.PAY_CANCELLED
        ):
            out = s.outstanding_amount
            if out > Decimal("0.00"):
                rows.append([s.id, s.customer.display_name, s.customer.email, s.plan_name_snapshot, s.subscription_amount, s.confirmed_amount_paid, out, s.expiry_date, s.payment_status])
        return (["Sub ID", "Customer", "Email", "Plan", "Subscription Amount", "Confirmed Paid", "Outstanding", "Expiry Date", "Payment Status"], rows)

    if report_type == "plan_distribution":
        qs = CustomerSubscription.objects.filter(is_current=True).values("plan_name_snapshot").annotate(
            total=Count("id"),
            active=Count("id", filter=Q(status=CustomerSubscription.STATUS_ACTIVE, expiry_date__gte=today)),
        ).order_by("-total")
        return (
            ["Plan", "Total Current Subscriptions", "Active Subscriptions"],
            [[r["plan_name_snapshot"], r["total"], r["active"]] for r in qs],
        )

    if report_type == "customer_usage":
        rows = []
        for u in User.objects.filter(role=User.ROLE_CUSTOMER).order_by("email"):
            biz_cnt = u.businesses.count()
            exec_mo = get_monthly_execution_usage(u)
            exec_tot = ProviderExecution.objects.filter(monitoring_run__business__owner=u).count()
            rows.append([u.id, u.display_name, u.email, biz_cnt, exec_mo, exec_tot])
        return (["Customer ID", "Name", "Email", "Businesses", "Executions (This Month)", "Executions (All Time)"], rows)

    if report_type == "api_consumption":
        qs = APIUsageLog.objects.all()
        if date_from:
            qs = qs.filter(logged_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(logged_at__date__lte=date_to)
        rows = list(
            qs.values("platform", "status")
            .annotate(calls=Count("id"), input_t=Sum("input_tokens"), output_t=Sum("output_tokens"), total_t=Sum("total_tokens"))
            .order_by("platform", "status")
        )
        return (
            ["Platform", "Status", "Calls", "Input Tokens", "Output Tokens", "Total Tokens"],
            [[r["platform"], r["status"], r["calls"], r["input_t"] or 0, r["output_t"] or 0, r["total_t"] or 0] for r in rows],
        )

    # failed_executions
    qs = ProviderExecution.objects.filter(
        status__in=[ProviderExecution.STATUS_FAILED, ProviderExecution.STATUS_RATE_LIMITED, ProviderExecution.STATUS_TIMEOUT]
    ).select_related("monitoring_run__business__owner")
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    return (
        ["Exec ID", "Run ID", "Business", "Customer", "Platform", "Status", "Attempts", "Error", "Date"],
        [
            [e.id, e.monitoring_run_id, e.monitoring_run.business.name, e.monitoring_run.business.owner.email, e.platform, e.status, e.attempt_count, e.error_message[:200], e.created_at.strftime("%Y-%m-%d %H:%M")]
            for e in qs.order_by("-created_at")[:500]
        ],
    )


REPORT_TYPES = [
    ("registrations", "Customer Registrations"),
    ("active_subscriptions", "Active Subscriptions"),
    ("expiring_subscriptions", "Expiring Subscriptions (Next 30d / Range)"),
    ("revenue", "Revenue (Received Manual Payments)"),
    ("outstanding", "Outstanding Balances"),
    ("plan_distribution", "Plan Distribution"),
    ("customer_usage", "Customer Usage"),
    ("api_consumption", "AI API Consumption"),
    ("failed_executions", "Failed Monitoring Executions"),
]


@admin_required
def admin_reports(request):
    report_type = (request.GET.get("type") or "revenue").strip()
    valid_types = {k for k, _ in REPORT_TYPES}
    if report_type not in valid_types:
        report_type = "revenue"
    date_from = _parse_date(request.GET.get("date_from", ""))
    date_to = _parse_date(request.GET.get("date_to", ""))

    headers, rows = _build_report_data(report_type, date_from, date_to)
    return render(
        request,
        "admin_portal/reports.html",
        {
            "report_types": REPORT_TYPES,
            "selected_type": report_type,
            "date_from": request.GET.get("date_from", ""),
            "date_to": request.GET.get("date_to", ""),
            "headers": headers,
            "rows": rows,
        },
    )


@admin_required
def admin_reports_export_csv(request, report_type: str):
    valid_types = {k for k, _ in REPORT_TYPES}
    if report_type not in valid_types:
        return HttpResponse("Unknown report type", status=400)
    date_from = _parse_date(request.GET.get("date_from", ""))
    date_to = _parse_date(request.GET.get("date_to", ""))

    headers, rows = _build_report_data(report_type, date_from, date_to)
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="geo-admin-{report_type}.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    writer = csv.writer(response)
    writer.writerow([_safe_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([_safe_csv_cell(c) for c in row])
    return response


# ---------------------------------------------------------------------------
# 8. Audit Log & Admin Settings
# ---------------------------------------------------------------------------


@admin_required
def audit_log_view(request):
    action_filter = (request.GET.get("action") or "").strip()
    qs = AdminAuditLog.objects.select_related("actor")
    if action_filter:
        qs = qs.filter(action__icontains=action_filter)
    page_obj = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "admin_portal/audit_log.html",
        {"page_obj": page_obj, "action_filter": action_filter},
    )


@admin_required
def admin_settings(request):
    if request.method == "POST":
        profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
        form = AdminProfileSettingsForm(request.POST, user=request.user)
        if form.is_valid():
            d = form.cleaned_data
            request.user.first_name = d["first_name"].strip()
            request.user.last_name = d.get("last_name", "").strip()
            request.user.email = d["email"]
            request.user.save(update_fields=["first_name", "last_name", "email"])
            profile.company_name = d.get("company_name", "").strip()
            profile.phone_number = d.get("phone_number", "").strip()
            profile.timezone_name = d.get("timezone_name", "Asia/Kolkata").strip()
            profile.save(update_fields=["company_name", "phone_number", "timezone_name", "updated_at"])
            messages.success(request, "Admin profile settings saved.")
            return redirect("admin_portal:settings")
    else:
        profile = getattr(request.user, "profile", None) or CustomerProfile(user=request.user)
        form = AdminProfileSettingsForm(
            user=request.user,
            initial={
                "first_name": request.user.first_name,
                "last_name": request.user.last_name,
                "email": request.user.email,
                "company_name": profile.company_name,
                "phone_number": profile.phone_number,
                "timezone_name": profile.timezone_name,
            },
        )
    return render(request, "admin_portal/settings.html", {"form": form})


# ---------------------------------------------------------------------------
# Access Request Review & Single-Use Activation Provisioning
# ---------------------------------------------------------------------------


def _generate_unique_username(email: str) -> str:
    import re
    base = re.sub(r"[^a-zA-Z0-9._-]", "", (email.split("@")[0] if "@" in email else email).lower())[:24] or "customer"
    candidate = base
    suffix = 1
    while User.objects.filter(username__iexact=candidate).exists():
        suffix += 1
        candidate = f"{base[:20]}{suffix}"
    return candidate


@admin_required
def access_requests_list(request):
    status_filter = (request.GET.get("status") or "").strip().lower()
    qs = AccessRequest.objects.select_related("assigned_plan", "provisioned_user", "reviewed_by").all()
    if status_filter:
        qs = qs.filter(status=status_filter)
    pending_count = AccessRequest.objects.filter(status=AccessRequest.STATUS_PENDING).count()
    plans = list(SubscriptionPlan.objects.filter(is_active=True).order_by("display_order", "name"))
    last_activation_link = request.session.pop("admin_last_activation_link", None)
    resp = render(
        request,
        "admin_portal/access_requests.html",
        {
            "requests_list": list(qs[:100]),
            "pending_count": pending_count,
            "status_filter": status_filter,
            "status_choices": AccessRequest.STATUS_CHOICES,
            "plans": plans,
            "last_activation_link": last_activation_link,
        },
    )
    if last_activation_link:
        resp["Cache-Control"] = "no-store"
    return resp


@admin_required
@require_POST
def access_request_approve(request, req_id: int):
    from django.db import transaction
    from apps.accounts.models import AccessRequest, build_activation_url, create_activation_token, send_activation_email

    plan_id = request.POST.get("plan_id")
    plan = SubscriptionPlan.objects.filter(pk=plan_id, is_active=True).first() if (plan_id and str(plan_id).isdigit()) else None
    if plan is None:
        messages.error(request, "Please select an active subscription plan before approving this access request.")
        return redirect("admin_portal:access_requests")

    billing_cycle = (request.POST.get("billing_cycle") or CustomerSubscription.CYCLE_MONTHLY).strip().lower()
    if billing_cycle == "yearly":
        billing_cycle = CustomerSubscription.CYCLE_ANNUAL
    if billing_cycle not in (CustomerSubscription.CYCLE_MONTHLY, CustomerSubscription.CYCLE_ANNUAL):
        billing_cycle = CustomerSubscription.CYCLE_MONTHLY

    now = timezone.now()
    with transaction.atomic():
        access_req = get_object_or_404(AccessRequest.objects.select_for_update(), pk=req_id)

        # Allow recovering an expired request that already has an inactive provisioned user
        if (
            access_req.status == AccessRequest.STATUS_EXPIRED
            and access_req.provisioned_user_id
            and not access_req.provisioned_user.is_active
        ):
            user = access_req.provisioned_user
            access_req.assigned_plan = plan
            access_req.billing_cycle = billing_cycle
            access_req.status = AccessRequest.STATUS_APPROVED
            access_req.reviewed_by = request.user
            access_req.reviewed_at = now
            access_req.save(update_fields=[
                "assigned_plan", "billing_cycle", "status", "reviewed_by", "reviewed_at", "updated_at"
            ])
            _, raw_token = create_activation_token(user, created_by=request.user, access_request=access_req)
            log_admin_action(
                actor=request.user,
                action="access_request.reapproved_resent",
                target_type="AccessRequest",
                target_id=access_req.id,
                target_label=access_req.email,
                new_values={"plan": plan.code, "user_id": user.id, "billing_cycle": billing_cycle},
                ip_address=get_client_ip(request),
            )
        elif access_req.status == AccessRequest.STATUS_PENDING:
            if User.objects.filter(email__iexact=access_req.email).exists():
                messages.error(request, f"An account with email '{access_req.email}' already exists. Manage it in the Customer Directory.")
                return redirect("admin_portal:access_requests")

            name_parts = access_req.full_name.strip().split(None, 1)
            first_name = name_parts[0][:150] if name_parts else access_req.full_name[:150]
            last_name = name_parts[1][:150] if len(name_parts) > 1 else ""

            user = User(
                username=_generate_unique_username(access_req.email),
                email=access_req.email.strip().lower(),
                first_name=first_name,
                last_name=last_name,
                role=User.ROLE_CUSTOMER,
                is_active=False,
                is_staff=False,
                is_superuser=False,
            )
            user.set_unusable_password()
            user.save()

            profile, _ = CustomerProfile.objects.get_or_create(user=user)
            profile.company_name = access_req.business_name[:200]
            profile.phone_number = access_req.phone_number[:32]
            profile.save(update_fields=["company_name", "phone_number", "updated_at"])

            # Subscription validity & AI Answer Credits start strictly upon customer activation!
            _, raw_token = create_activation_token(
                user,
                created_by=request.user,
                access_request=access_req,
            )
            access_req.status = AccessRequest.STATUS_APPROVED
            access_req.reviewed_by = request.user
            access_req.reviewed_at = now
            access_req.provisioned_user = user
            access_req.assigned_plan = plan
            access_req.billing_cycle = billing_cycle
            access_req.save(update_fields=[
                "status", "reviewed_by", "reviewed_at", "provisioned_user", "assigned_plan", "billing_cycle", "updated_at"
            ])
            log_admin_action(
                actor=request.user,
                action="access_request.approved",
                target_type="AccessRequest",
                target_id=access_req.id,
                target_label=access_req.email,
                new_values={"plan": plan.code, "user_id": user.id, "billing_cycle": billing_cycle, "subscription_deferred_to_activation": True},
                ip_address=get_client_ip(request),
            )
        else:
            messages.warning(request, f"Request for '{access_req.business_name}' is already {access_req.get_status_display()}.")
            return redirect("admin_portal:access_requests")

    try:
        activation_url = send_activation_email(request, user, raw_token, plan_name=plan.name)
        messages.success(
            request,
            f"Approved '{access_req.business_name}' ({plan.name}). A single-use activation link was sent to {user.email}; subscription validity begins upon activation.",
        )
    except Exception:
        activation_url = build_activation_url(request, raw_token)
        messages.warning(
            request,
            f"Approved '{access_req.business_name}' ({plan.name}), but email delivery failed. Share the one-time activation link below securely.",
        )
    request.session["admin_last_activation_link"] = {"email": user.email, "url": activation_url}
    return redirect("admin_portal:access_requests")


@admin_required
@require_POST
def access_request_reject(request, req_id: int):
    from apps.accounts.models import AccessRequest

    access_req = get_object_or_404(AccessRequest, pk=req_id)
    reason = (request.POST.get("rejection_reason") or "").strip()[:500]
    access_req.status = AccessRequest.STATUS_REJECTED
    access_req.rejection_reason = reason
    access_req.reviewed_by = request.user
    access_req.reviewed_at = timezone.now()
    access_req.save(update_fields=["status", "rejection_reason", "reviewed_by", "reviewed_at", "updated_at"])
    log_admin_action(
        actor=request.user,
        action="access_request.rejected",
        target_type="AccessRequest",
        target_id=access_req.id,
        target_label=access_req.email,
        new_values={"reason": reason},
        ip_address=get_client_ip(request),
    )
    messages.info(request, f"Rejected access request for '{access_req.business_name}'.")
    return redirect("admin_portal:access_requests")


@admin_required
@require_POST
def access_request_resend(request, req_id: int):
    from apps.accounts.models import AccessRequest, build_activation_url, create_activation_token, send_activation_email

    access_req = get_object_or_404(AccessRequest, pk=req_id)
    user = access_req.provisioned_user
    if user is None or user.is_active or access_req.status not in (AccessRequest.STATUS_APPROVED, AccessRequest.STATUS_EXPIRED):
        messages.warning(request, "Cannot resend activation link: no inactive provisioned user is linked to this request.")
        return redirect("admin_portal:access_requests")

    _, raw_token = create_activation_token(user, created_by=request.user, access_request=access_req)
    access_req.status = AccessRequest.STATUS_APPROVED
    access_req.save(update_fields=["status", "updated_at"])
    plan_name = access_req.assigned_plan.name if access_req.assigned_plan else ""
    try:
        activation_url = send_activation_email(request, user, raw_token, plan_name=plan_name)
        messages.success(request, f"Sent a fresh single-use activation link to {user.email}.")
    except Exception:
        activation_url = build_activation_url(request, raw_token)
        messages.warning(request, "Email delivery failed; share the one-time activation link below securely.")
    request.session["admin_last_activation_link"] = {"email": user.email, "url": activation_url}
    log_admin_action(
        actor=request.user,
        action="access_request.activation_resent",
        target_type="AccessRequest",
        target_id=access_req.id,
        target_label=access_req.email,
        ip_address=get_client_ip(request),
    )
    return redirect("admin_portal:access_requests")
