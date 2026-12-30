"""Admin Portal views for AI Answer Credit Management (overview, customers, ledger, rates, manual top-ups)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.accounts.permissions import admin_required
from apps.admin_portal.forms import AdminCreditAdjustmentForm, ProviderCreditRateForm
from apps.businesses.models import Business
from apps.subscriptions.credit_services import (
    ZERO,
    _q2,
    admin_grant_or_adjust_credits,
    ensure_period_credit_grant,
    expire_due_credit_balances,
    get_model_credit_rate_coverage,
)
from apps.subscriptions.models import (
    CreditBalance,
    CreditTransaction,
    CustomerSubscription,
    ProviderCreditRate,
)
from apps.subscriptions.services import get_client_ip, log_admin_action


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


@admin_required
def ai_credits_overview(request):
    """Read-only overview of platform-wide AI Answer Credits (grants/expiries run via lifecycle & Celery Beat)."""
    today = timezone.localdate()
    month_start = today.replace(day=1)

    active_subs_count = (
        CustomerSubscription.objects.filter(
            is_current=True,
            status=CustomerSubscription.STATUS_ACTIVE,
            start_date__lte=today,
            expiry_date__gte=today,
        )
        .exclude(scope=CustomerSubscription.SCOPE_BUSINESS, business__isnull=True)
        .count()
    )
    subs_missing_balance = (
        CustomerSubscription.objects.filter(
            is_current=True,
            status=CustomerSubscription.STATUS_ACTIVE,
            start_date__lte=today,
            expiry_date__gte=today,
        )
        .exclude(scope=CustomerSubscription.SCOPE_BUSINESS, business__isnull=True)
        .exclude(credit_balances__is_expired=False, credit_balances__period_start__lte=today, credit_balances__period_end__gte=today)
        .count()
    )

    tx_month = CreditTransaction.objects.filter(created_at__date__gte=month_start)
    granted_month = _q2(
        tx_month.filter(
            transaction_type__in=[CreditTransaction.TX_MONTHLY_GRANT, CreditTransaction.TX_BONUS_GRANT]
        ).aggregate(total=Sum("credit_amount"))["total"] or ZERO
    )
    consumed_month = _q2(
        tx_month.filter(transaction_type=CreditTransaction.TX_CONSUMPTION).aggregate(total=Sum("credit_amount"))["total"] or ZERO
    )
    released_month = _q2(
        tx_month.filter(transaction_type=CreditTransaction.TX_RELEASE).aggregate(total=Sum("credit_amount"))["total"] or ZERO
    )
    expired_raw = tx_month.filter(transaction_type=CreditTransaction.TX_EXPIRY).aggregate(total=Sum("credit_amount"))["total"] or ZERO
    expired_month = _q2(abs(expired_raw))

    active_bals = list(CreditBalance.objects.filter(is_expired=False).select_related("customer", "subscription", "business"))
    reserved_now = _q2(sum((b.reserved_credits for b in active_bals), ZERO))
    available_now = _q2(sum((b.available_credits for b in active_bals), ZERO))

    approaching = [b for b in active_bals if b.total_allowance > ZERO and 75.0 <= b.utilization_pct < 100.0]
    exhausted = [b for b in active_bals if b.total_allowance > ZERO and b.available_credits <= ZERO]
    placeholder_rates_count = ProviderCreditRate.objects.filter(is_active=True, is_placeholder=True).count()
    recent_transactions = list(
        CreditTransaction.objects.select_related("customer", "business", "subscription", "monitoring_run", "actor")
        .order_by("-created_at", "-id")[:15]
    )

    return render(
        request,
        "admin_portal/ai_credits_overview.html",
        {
            "active_tab": "overview",
            "month_label": month_start.strftime("%B %Y"),
            "granted_month": granted_month,
            "consumed_month": consumed_month,
            "reserved_now": reserved_now,
            "released_month": released_month,
            "expired_month": expired_month,
            "available_now": available_now,
            "approaching": approaching,
            "exhausted": exhausted,
            "placeholder_rates_count": placeholder_rates_count,
            "subs_missing_balance": subs_missing_balance,
            "active_subs_count": active_subs_count,
            "recent_transactions": recent_transactions,
        },
    )


@admin_required
def ai_credits_customers(request):
    """Read-only customer-level AI Answer Credit balances covering account-wide and business-specific pools."""
    q = (request.GET.get("q") or "").strip()
    scope_filter = (request.GET.get("scope") or "").strip()

    customers_qs = User.objects.filter(role=User.ROLE_CUSTOMER).order_by("first_name", "email", "id")
    if q:
        customers_qs = customers_qs.filter(
            Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q)
        )

    page_obj = Paginator(customers_qs, 20).get_page(request.GET.get("page"))
    rows = []
    for cust in page_obj.object_list:
        bal_qs = (
            CreditBalance.objects.filter(customer=cust, is_expired=False)
            .select_related("subscription", "business")
            .order_by("scope", "business__name", "-period_start", "-id")
        )
        if scope_filter in (CustomerSubscription.SCOPE_ACCOUNT, CustomerSubscription.SCOPE_BUSINESS):
            bal_qs = bal_qs.filter(scope=scope_filter)
        bals = list(bal_qs)
        acct_bal = next((b for b in bals if b.scope == CustomerSubscription.SCOPE_ACCOUNT), None)
        biz_bals = [b for b in bals if b.scope == CustomerSubscription.SCOPE_BUSINESS]
        for b in bals:
            if b.period_end < b.subscription.expiry_date:
                b.next_renewal = b.period_end + timedelta(days=1)
            else:
                b.next_renewal = b.subscription.expiry_date + timedelta(days=1)
        rows.append(
            {
                "customer": cust,
                "account_balance": acct_bal,
                "business_balances": biz_bals,
                "all_balances": bals,
                "total_allowance": _q2(sum((b.total_allowance for b in bals), ZERO)),
                "total_consumed": _q2(sum((b.consumed_credits for b in bals), ZERO)),
                "total_reserved": _q2(sum((b.reserved_credits for b in bals), ZERO)),
                "total_available": _q2(sum((b.available_credits for b in bals), ZERO)),
            }
        )

    return render(
        request,
        "admin_portal/ai_credits_customers.html",
        {
            "active_tab": "customers",
            "page_obj": page_obj,
            "rows": rows,
            "q": q,
            "scope_filter": scope_filter,
        },
    )


@admin_required
def ai_credits_transactions(request):
    """Filterable, searchable, sortable, paginated immutable AI Answer Credit ledger."""
    q = (request.GET.get("q") or "").strip()
    customer_id = (request.GET.get("customer") or "").strip()
    business_id = (request.GET.get("business") or "").strip()
    tx_type = (request.GET.get("type") or "").strip()
    start_date = _parse_date(request.GET.get("start_date", ""))
    end_date = _parse_date(request.GET.get("end_date", ""))
    sort = (request.GET.get("sort") or "-created_at").strip()

    allowed_sorts = {
        "-created_at": ("-created_at", "-id"),
        "created_at": ("created_at", "id"),
        "-credit_amount": ("-credit_amount", "-id"),
        "credit_amount": ("credit_amount", "id"),
    }
    order_fields = allowed_sorts.get(sort, ("-created_at", "-id"))

    qs = CreditTransaction.objects.select_related(
        "customer", "business", "subscription", "monitoring_run", "actor"
    ).order_by(*order_fields)

    if customer_id.isdigit():
        qs = qs.filter(customer_id=int(customer_id))
    if business_id.isdigit():
        qs = qs.filter(business_id=int(business_id))
    if tx_type:
        qs = qs.filter(transaction_type=tx_type)
    if start_date:
        qs = qs.filter(created_at__date__gte=start_date)
    if end_date:
        qs = qs.filter(created_at__date__lte=end_date)
    if q:
        qs = qs.filter(
            Q(reason__icontains=q)
            | Q(customer__email__icontains=q)
            | Q(customer__username__icontains=q)
            | Q(business_name_snapshot__icontains=q)
            | Q(model_identifier__icontains=q)
            | Q(idempotency_key__icontains=q)
        )

    page_obj = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "admin_portal/ai_credits_transactions.html",
        {
            "active_tab": "transactions",
            "page_obj": page_obj,
            "customers": User.objects.filter(role=User.ROLE_CUSTOMER).order_by("email"),
            "businesses": Business.objects.order_by("name"),
            "tx_types": CreditTransaction.TX_TYPE_CHOICES,
            "q": q,
            "customer_id": customer_id,
            "business_id": business_id,
            "tx_type": tx_type,
            "start_date": start_date.isoformat() if start_date else "",
            "end_date": end_date.isoformat() if end_date else "",
            "sort": sort,
        },
    )


@admin_required
def ai_credits_rates(request):
    """Manage versioned ProviderCreditRate records (audited; never alters historical executions)."""
    if request.method == "POST":
        form = ProviderCreditRateForm(request.POST)
        if form.is_valid():
            rate = form.save(commit=False)
            rate.is_placeholder = False
            rate.created_by = request.user
            rate.updated_by = request.user
            rate.save()
            log_admin_action(
                actor=request.user,
                action="credit_rate.created",
                target_type="ProviderCreditRate",
                target_id=rate.id,
                target_label=f"{rate.provider}/{rate.model} ({rate.version_label})",
                new_values={
                    "provider": rate.provider,
                    "model": rate.model,
                    "operation_type": rate.operation_type,
                    "search_mode": rate.search_mode,
                    "credits_per_unit": str(rate.credits_per_unit),
                    "version_label": rate.version_label,
                    "effective_from": rate.effective_from.isoformat(),
                    "effective_to": rate.effective_to.isoformat() if rate.effective_to else None,
                    "is_active": rate.is_active,
                },
                ip_address=get_client_ip(request),
            )
            messages.success(
                request,
                f"Created credit rate {rate.provider.upper()}/{rate.model} [{rate.version_label}] = {rate.credits_per_unit} credits.",
            )
            return redirect("admin_portal:ai_credits_rates")
    else:
        form = ProviderCreditRateForm(initial={"effective_from": timezone.localdate()})

    rates = list(ProviderCreditRate.objects.all().order_by("provider", "model", "operation_type", "-effective_from", "-id"))
    coverage = get_model_credit_rate_coverage()
    return render(
        request,
        "admin_portal/ai_credits_rates.html",
        {
            "active_tab": "rates",
            "form": form,
            "rates": rates,
            "coverage": coverage,
            "current_provider_mode": coverage[0]["ai_provider_mode"] if coverage else "mock",
        },
    )


@admin_required
@require_POST
def ai_credits_rate_toggle(request, rate_id: int):
    rate = get_object_or_404(ProviderCreditRate, pk=rate_id)
    prev_active = rate.is_active
    rate.is_active = not rate.is_active
    rate.updated_by = request.user
    rate.save(update_fields=["is_active", "updated_by", "updated_at"])
    log_admin_action(
        actor=request.user,
        action="credit_rate.toggled",
        target_type="ProviderCreditRate",
        target_id=rate.id,
        target_label=f"{rate.provider}/{rate.model} ({rate.version_label})",
        previous_values={"is_active": prev_active},
        new_values={"is_active": rate.is_active},
        ip_address=get_client_ip(request),
    )
    messages.success(
        request,
        f"Credit rate {rate.provider.upper()}/{rate.model} ({rate.version_label}) is now {'Active' if rate.is_active else 'Inactive'}.",
    )
    return redirect("admin_portal:ai_credits_rates")


@admin_required
def ai_credits_adjust(request):
    """Manual Admin AI Answer Credit top-up, bonus grant, or controlled correction (no payment gateway)."""
    initial = {}
    if (request.GET.get("customer") or "").isdigit():
        initial["customer"] = int(request.GET["customer"])
    if (request.GET.get("subscription") or "").isdigit():
        initial["subscription"] = int(request.GET["subscription"])
        sub = CustomerSubscription.objects.filter(pk=initial["subscription"]).first()
        if sub:
            initial["customer"] = sub.customer_id

    if request.method == "POST":
        form = AdminCreditAdjustmentForm(request.POST)
        if form.is_valid():
            try:
                tx = admin_grant_or_adjust_credits(
                    customer=form.cleaned_data["customer"],
                    subscription=form.cleaned_data["subscription"],
                    credit_amount=form.cleaned_data["credit_amount"],
                    transaction_type=form.cleaned_data["transaction_type"],
                    reason=form.cleaned_data["reason"],
                    actor=request.user,
                    ip_address=get_client_ip(request),
                )
                messages.success(
                    request,
                    f"Recorded {tx.get_transaction_type_display()} of {tx.credit_amount:+} credit(s) "
                    f"for {tx.customer.email} [{tx.balance.scope_label}]. New available balance: {tx.resulting_balance} credits.",
                )
                return redirect("admin_portal:ai_credits_transactions")
            except ValueError as exc:
                form.add_error(None, str(exc))
    else:
        form = AdminCreditAdjustmentForm(initial=initial)

    recent_manual = list(
        CreditTransaction.objects.filter(
            transaction_type__in=[
                CreditTransaction.TX_BONUS_GRANT,
                CreditTransaction.TX_ADMIN_ADJUSTMENT,
                CreditTransaction.TX_CORRECTION,
            ]
        )
        .select_related("customer", "business", "subscription", "actor")
        .order_by("-created_at", "-id")[:15]
    )

    return render(
        request,
        "admin_portal/ai_credits_adjust.html",
        {
            "active_tab": "adjust",
            "form": form,
            "recent_manual": recent_manual,
        },
    )
