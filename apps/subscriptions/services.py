"""Domain services for manual subscription lifecycle, manual payment accounting, and audit logging.

No online payment gateway is integrated here. All subscription assignments and payment
updates are explicit Admin actions with full history and audit trails.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import CustomerProfile, User
from apps.subscriptions.models import (
    AdminAuditLog,
    CustomerSubscription,
    PaymentHistory,
    SubscriptionHistory,
    SubscriptionPayment,
    SubscriptionPlan,
)


class SubscriptionError(ValueError):
    """Raised on invalid subscription or payment lifecycle operations."""


def get_client_ip(request) -> Optional[str]:
    if request is None:
        return None
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()[:45] or None
    return (request.META.get("REMOTE_ADDR") or "").strip()[:45] or None


def log_admin_action(
    *,
    actor: Optional[User],
    action: str,
    target_type: str,
    target_id="",
    target_label: str = "",
    previous_values: Optional[dict] = None,
    new_values: Optional[dict] = None,
    ip_address: Optional[str] = None,
) -> AdminAuditLog:
    return AdminAuditLog.objects.create(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        target_label=(target_label or "")[:255],
        previous_values=previous_values or {},
        new_values=new_values or {},
        ip_address=ip_address,
    )


RECEIVED_PAYMENT_STATUSES = frozenset({
    CustomerSubscription.PAY_PAID,
    CustomerSubscription.PAY_PARTIALLY_PAID,
})
UNRECEIVED_PAYMENT_STATUSES = frozenset({
    CustomerSubscription.PAY_PENDING,
    CustomerSubscription.PAY_OVERDUE,
    CustomerSubscription.PAY_CANCELLED,
})


def validate_payment_consistency(status: str, is_received: bool) -> None:
    """Enforce consistent pairing between payment status and `is_received` in the service layer."""
    if status in UNRECEIVED_PAYMENT_STATUSES and is_received:
        raise SubscriptionError(
            f"A payment with status '{status}' cannot be marked as received. "
            "Use 'partially_paid' or 'paid' when funds have actually been received."
        )
    if status in RECEIVED_PAYMENT_STATUSES and not is_received:
        raise SubscriptionError(
            f"A payment with status '{status}' must be confirmed as received (`is_received=True`)."
        )


def compute_collected_revenue(payments_qs=None) -> Decimal:
    """Return total revenue from confirmed received payments (`paid` / `partially_paid` and `is_received=True`)."""
    qs = payments_qs if payments_qs is not None else SubscriptionPayment.objects.all()
    agg = (
        qs.filter(
            is_received=True,
            status__in=list(RECEIVED_PAYMENT_STATUSES),
        )
        .aggregate(total=Sum("amount"))
    )
    return agg["total"] or Decimal("0.00")


def sync_expired_subscriptions(today: Optional[date] = None) -> int:
    """Transition active subscriptions past expiry_date to `expired` with audit history.

    Never modifies payment records or customer GEO monitoring data.
    """
    ref_date = today or timezone.localdate()
    expired_qs = CustomerSubscription.objects.filter(
        status=CustomerSubscription.STATUS_ACTIVE,
        expiry_date__lt=ref_date,
    ).select_related("customer")
    count = 0
    for sub in expired_qs:
        with transaction.atomic():
            locked = CustomerSubscription.objects.select_for_update().get(pk=sub.pk)
            if locked.status != CustomerSubscription.STATUS_ACTIVE or locked.expiry_date >= ref_date:
                continue
            prev_status = locked.status
            locked.status = CustomerSubscription.STATUS_EXPIRED
            locked.save(update_fields=["status", "updated_at"])
            SubscriptionHistory.objects.create(
                subscription=locked,
                customer=locked.customer,
                action=SubscriptionHistory.ACTION_EXPIRED,
                previous_plan_name=locked.plan_name_snapshot,
                new_plan_name=locked.plan_name_snapshot,
                previous_status=prev_status,
                new_status=locked.status,
                previous_payment_status=locked.payment_status,
                new_payment_status=locked.payment_status,
                previous_amount=locked.subscription_amount,
                new_amount=locked.subscription_amount,
                notes=f"Automatically marked expired on {ref_date.isoformat()} (expiry was {locked.expiry_date.isoformat()}).",
            )
            try:
                from apps.subscriptions.credit_services import _expire_balance_locked
                from apps.subscriptions.models import CreditBalance

                for bal in CreditBalance.objects.select_for_update().filter(subscription=locked, is_expired=False):
                    _expire_balance_locked(
                        bal,
                        reason=f"Unused credits expired when subscription expired on {ref_date.isoformat()}.",
                        idempotency_key=f"expiry:{bal.id}",
                        mark_expired=True,
                    )
            except Exception:
                pass
            count += 1
    try:
        from apps.subscriptions.credit_services import expire_due_credit_balances

        expire_due_credit_balances(today=ref_date)
    except Exception:
        pass
    return count


def _recalculate_subscription_payment_status(
    subscription: CustomerSubscription,
    *,
    actor: Optional[User] = None,
    explicit_status: Optional[str] = None,
    notes: str = "",
) -> str:
    prev_pay_status = subscription.payment_status
    confirmed_paid = subscription.confirmed_amount_paid
    sub_amount = subscription.subscription_amount or Decimal("0.00")

    if explicit_status == CustomerSubscription.PAY_CANCELLED and confirmed_paid == Decimal("0.00"):
        new_pay_status = CustomerSubscription.PAY_CANCELLED
    elif confirmed_paid >= sub_amount and sub_amount > Decimal("0.00"):
        new_pay_status = CustomerSubscription.PAY_PAID
    elif sub_amount == Decimal("0.00") and explicit_status == CustomerSubscription.PAY_PAID:
        new_pay_status = CustomerSubscription.PAY_PAID
    elif confirmed_paid > Decimal("0.00"):
        new_pay_status = CustomerSubscription.PAY_PARTIALLY_PAID
    elif explicit_status in {
        CustomerSubscription.PAY_OVERDUE,
        CustomerSubscription.PAY_CANCELLED,
        CustomerSubscription.PAY_PENDING,
    }:
        new_pay_status = explicit_status
    else:
        new_pay_status = CustomerSubscription.PAY_PENDING

    if new_pay_status != prev_pay_status:
        subscription.payment_status = new_pay_status
        subscription.save(update_fields=["payment_status", "updated_at"])
        SubscriptionHistory.objects.create(
            subscription=subscription,
            customer=subscription.customer,
            action=SubscriptionHistory.ACTION_PAYMENT_STATUS_CHANGED,
            previous_plan_name=subscription.plan_name_snapshot,
            new_plan_name=subscription.plan_name_snapshot,
            previous_status=subscription.status,
            new_status=subscription.status,
            previous_payment_status=prev_pay_status,
            new_payment_status=new_pay_status,
            previous_amount=subscription.subscription_amount,
            new_amount=subscription.subscription_amount,
            details={"confirmed_paid": str(confirmed_paid), "outstanding": str(subscription.outstanding_amount)},
            notes=notes or "Payment status recalculated from manual payment records.",
            changed_by=actor,
        )
    return new_pay_status


def _sync_profile_fallback_fields(customer: User, plan: SubscriptionPlan) -> None:
    profile, _ = CustomerProfile.objects.get_or_create(user=customer)
    if plan.code in {
        CustomerProfile.PLAN_STARTER,
        CustomerProfile.PLAN_GROWTH,
        CustomerProfile.PLAN_AGENCY,
    }:
        profile.plan_tier = plan.code
    profile.max_businesses = plan.max_businesses
    profile.save(update_fields=["plan_tier", "max_businesses", "updated_at"])


@transaction.atomic
def assign_subscription(
    *,
    customer: User,
    plan: SubscriptionPlan,
    billing_cycle: str,
    subscription_amount: Decimal,
    start_date: date,
    expiry_date: date,
    payment_status: str,
    payment_method: str,
    business=None,
    reference_number: str = "",
    admin_remarks: str = "",
    initial_payment_amount: Optional[Decimal] = None,
    initial_payment_received: bool = False,
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
    change_action: str = SubscriptionHistory.ACTION_ASSIGNED,
) -> CustomerSubscription:
    """Manually assign a subscription plan to a customer with full snapshot & history."""
    if customer.role != User.ROLE_CUSTOMER:
        raise SubscriptionError("Subscriptions can only be assigned to Customer accounts.")
    if not plan.is_active:
        raise SubscriptionError(f"Plan '{plan.name}' is inactive and cannot be assigned to a customer.")
    if expiry_date < start_date:
        raise SubscriptionError("Expiry date cannot be earlier than start date.")
    if subscription_amount < Decimal("0.00"):
        raise SubscriptionError("Subscription amount cannot be negative.")
    if business is not None and business.owner_id != customer.id:
        raise SubscriptionError("Selected business does not belong to the selected customer.")

    # Enforce payment consistency BEFORE creating subscription records
    init_amt = initial_payment_amount or Decimal("0.00")
    if init_amt < Decimal("0.00"):
        raise SubscriptionError("Initial payment amount cannot be negative.")
    if init_amt > Decimal("0.00") and initial_payment_received and init_amt > subscription_amount:
        raise SubscriptionError(
            f"Initial payment ({init_amt}) exceeds subscription amount ({subscription_amount}). Overpayments are not allowed."
        )
    if subscription_amount > Decimal("0.00"):
        confirmed_init = init_amt if initial_payment_received else Decimal("0.00")
        if payment_status == CustomerSubscription.PAY_PAID and confirmed_init < subscription_amount:
            raise SubscriptionError(
                "A subscription cannot be marked Paid unless the full subscription amount is confirmed as received."
            )
        if payment_status == CustomerSubscription.PAY_PARTIALLY_PAID and confirmed_init <= Decimal("0.00"):
            raise SubscriptionError(
                "A subscription cannot be marked Partially Paid without a confirmed received payment greater than zero."
            )
        if payment_status in UNRECEIVED_PAYMENT_STATUSES and confirmed_init > Decimal("0.00"):
            raise SubscriptionError(
                f"Cannot set subscription payment status to '{payment_status}' when a received payment of {confirmed_init} is provided."
            )

    # Supersede existing current subscription in the same explicit scope without deleting history or payments
    scope = (
        CustomerSubscription.SCOPE_BUSINESS
        if business is not None
        else CustomerSubscription.SCOPE_ACCOUNT
    )
    business_name_snapshot = business.name if business is not None else ""

    prev_qs = CustomerSubscription.objects.select_for_update().filter(
        customer=customer,
        is_current=True,
        scope=scope,
    )
    if business is not None:
        prev_qs = prev_qs.filter(business=business)
    else:
        prev_qs = prev_qs.filter(business__isnull=True)
    previous_sub = prev_qs.first()
    prev_plan_name = previous_sub.plan_name_snapshot if previous_sub else ""
    prev_status = previous_sub.status if previous_sub else ""
    prev_pay_status = previous_sub.payment_status if previous_sub else ""
    prev_amount = previous_sub.subscription_amount if previous_sub else None

    for old in prev_qs:
        old.is_current = False
        if old.status == CustomerSubscription.STATUS_ACTIVE:
            old.status = CustomerSubscription.STATUS_SUPERSEDED
        old.save(update_fields=["is_current", "status", "updated_at"])

    initial_status = (
        CustomerSubscription.STATUS_EXPIRED
        if expiry_date < timezone.localdate()
        else CustomerSubscription.STATUS_ACTIVE
    )

    sub = CustomerSubscription.objects.create(
        customer=customer,
        scope=scope,
        business=business,
        business_name_snapshot=business_name_snapshot,
        plan=plan,
        plan_name_snapshot=plan.name,
        plan_code_snapshot=plan.code,
        limits_snapshot=plan.to_limits_snapshot(),
        billing_cycle=billing_cycle,
        subscription_amount=subscription_amount,
        start_date=start_date,
        expiry_date=expiry_date,
        status=initial_status,
        payment_status=payment_status,
        payment_method=payment_method,
        reference_number=(reference_number or "").strip(),
        admin_remarks=(admin_remarks or "").strip(),
        is_current=True,
        assigned_by=actor,
    )

    SubscriptionHistory.objects.create(
        subscription=sub,
        customer=customer,
        action=change_action,
        previous_plan_name=prev_plan_name,
        new_plan_name=sub.plan_name_snapshot,
        previous_status=prev_status,
        new_status=sub.status,
        previous_payment_status=prev_pay_status,
        new_payment_status=sub.payment_status,
        previous_amount=prev_amount,
        new_amount=sub.subscription_amount,
        details={
            "billing_cycle": billing_cycle,
            "start_date": start_date.isoformat(),
            "expiry_date": expiry_date.isoformat(),
            "scope": scope,
            "business_id": business.id if business else None,
            "business_name_snapshot": business_name_snapshot,
            "superseded_subscription_id": previous_sub.id if previous_sub else None,
        },
        notes=admin_remarks or f"Subscription {change_action} manually.",
        changed_by=actor,
    )

    # Record initial payment strictly from explicit amount entered (never assumed equal to plan price)
    if initial_payment_amount is not None and initial_payment_amount > Decimal("0.00"):
        if initial_payment_received:
            init_status = (
                CustomerSubscription.PAY_PAID
                if initial_payment_amount >= subscription_amount
                else CustomerSubscription.PAY_PARTIALLY_PAID
            )
        else:
            init_status = (
                payment_status
                if payment_status in UNRECEIVED_PAYMENT_STATUSES
                else CustomerSubscription.PAY_PENDING
            )
        record_manual_payment(
            subscription=sub,
            amount=initial_payment_amount,
            payment_date=start_date,
            payment_method=payment_method,
            status=init_status,
            is_received=initial_payment_received,
            reference_number=reference_number,
            remarks=admin_remarks or "Initial payment recorded during subscription assignment.",
            actor=actor,
            ip_address=ip_address,
        )

    if business is None:
        _sync_profile_fallback_fields(customer, plan)

    from apps.subscriptions.credit_services import handle_subscription_transition_credits

    handle_subscription_transition_credits(previous_sub, sub, change_action, actor=actor)

    log_admin_action(
        actor=actor,
        action=f"subscription.{change_action}",
        target_type="CustomerSubscription",
        target_id=sub.id,
        target_label=f"{customer.email} — {plan.name}",
        previous_values={
            "plan": prev_plan_name,
            "status": prev_status,
            "payment_status": prev_pay_status,
            "amount": str(prev_amount) if prev_amount is not None else "",
        } if previous_sub else {},
        new_values={
            "plan": sub.plan_name_snapshot,
            "scope": scope,
            "business_name_snapshot": business_name_snapshot,
            "billing_cycle": sub.billing_cycle,
            "amount": str(sub.subscription_amount),
            "start_date": start_date.isoformat(),
            "expiry_date": expiry_date.isoformat(),
            "payment_status": sub.payment_status,
            "status": sub.status,
        },
        ip_address=ip_address,
    )
    return sub


@transaction.atomic
def change_subscription_plan(
    *,
    current_subscription: CustomerSubscription,
    new_plan: SubscriptionPlan,
    billing_cycle: str,
    subscription_amount: Decimal,
    start_date: date,
    expiry_date: date,
    payment_status: str,
    payment_method: str,
    reference_number: str = "",
    admin_remarks: str = "",
    initial_payment_amount: Optional[Decimal] = None,
    initial_payment_received: bool = False,
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
) -> CustomerSubscription:
    """Renew, upgrade, or downgrade a subscription while preserving full history & payments."""
    if current_subscription.scope == CustomerSubscription.SCOPE_BUSINESS and current_subscription.business is None:
        raise SubscriptionError(
            "Cannot renew or change a business-specific subscription whose business has been deleted. "
            "Assign a new subscription to an active business or account scope instead."
        )
    if new_plan.id == current_subscription.plan_id:
        action = SubscriptionHistory.ACTION_RENEWED
    elif new_plan.monthly_price > current_subscription.plan.monthly_price:
        action = SubscriptionHistory.ACTION_UPGRADED
    elif new_plan.monthly_price < current_subscription.plan.monthly_price:
        action = SubscriptionHistory.ACTION_DOWNGRADED
    else:
        action = SubscriptionHistory.ACTION_UPDATED

    return assign_subscription(
        customer=current_subscription.customer,
        plan=new_plan,
        billing_cycle=billing_cycle,
        subscription_amount=subscription_amount,
        start_date=start_date,
        expiry_date=expiry_date,
        payment_status=payment_status,
        payment_method=payment_method,
        business=current_subscription.business,
        reference_number=reference_number,
        admin_remarks=admin_remarks,
        initial_payment_amount=initial_payment_amount,
        initial_payment_received=initial_payment_received,
        actor=actor,
        ip_address=ip_address,
        change_action=action,
    )


@transaction.atomic
def deactivate_subscription(
    *,
    subscription: CustomerSubscription,
    reason: str = "",
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
) -> CustomerSubscription:
    locked = CustomerSubscription.objects.select_for_update().get(pk=subscription.pk)
    prev_status = locked.status
    locked.status = CustomerSubscription.STATUS_DEACTIVATED
    locked.is_current = False
    locked.save(update_fields=["status", "is_current", "updated_at"])

    from apps.subscriptions.credit_services import _expire_balance_locked
    from apps.subscriptions.models import CreditBalance

    for bal in CreditBalance.objects.select_for_update().filter(subscription=locked, is_expired=False):
        _expire_balance_locked(
            bal,
            reason=reason or "Unused credits expired upon subscription deactivation.",
            actor=actor,
            idempotency_key=f"expiry:deact:{bal.id}",
            mark_expired=True,
        )

    SubscriptionHistory.objects.create(
        subscription=locked,
        customer=locked.customer,
        action=SubscriptionHistory.ACTION_DEACTIVATED,
        previous_plan_name=locked.plan_name_snapshot,
        new_plan_name=locked.plan_name_snapshot,
        previous_status=prev_status,
        new_status=locked.status,
        previous_payment_status=locked.payment_status,
        new_payment_status=locked.payment_status,
        previous_amount=locked.subscription_amount,
        new_amount=locked.subscription_amount,
        notes=reason or "Subscription deactivated by Admin.",
        changed_by=actor,
    )
    log_admin_action(
        actor=actor,
        action="subscription.deactivated",
        target_type="CustomerSubscription",
        target_id=locked.id,
        target_label=f"{locked.customer.email} — {locked.plan_name_snapshot}",
        previous_values={"status": prev_status},
        new_values={"status": locked.status, "reason": reason},
        ip_address=ip_address,
    )
    return locked


@transaction.atomic
def deactivate_subscriptions_for_deleted_business(
    business,
    *,
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
    source: str = "application",
) -> list[CustomerSubscription]:
    """Snapshot, deactivate, and audit business-specific subscriptions before Business deletion.

    Idempotent across Customer Portal, Django Admin (single/bulk), and ORM `pre_delete` paths:
    already deactivated/non-current rows preserve their business name snapshot and scope without
    emitting duplicate SubscriptionHistory or AdminAuditLog entries.
    """
    biz_pk = business.pk
    name = business.name
    subs = list(
        CustomerSubscription.objects.select_for_update(of=("self",))
        .filter(business_id=biz_pk)
        .select_related("customer")
    )
    deactivated: list[CustomerSubscription] = []
    for sub in subs:
        prev_status = sub.status
        prev_is_current = sub.is_current
        needs_deactivation = prev_is_current or prev_status == CustomerSubscription.STATUS_ACTIVE
        sub.scope = CustomerSubscription.SCOPE_BUSINESS
        if name:
            sub.business_name_snapshot = name
        if needs_deactivation:
            sub.is_current = False
            if sub.status == CustomerSubscription.STATUS_ACTIVE:
                sub.status = CustomerSubscription.STATUS_DEACTIVATED
        sub.save(update_fields=["scope", "business_name_snapshot", "is_current", "status", "updated_at"])

        if needs_deactivation:
            from apps.subscriptions.credit_services import _expire_balance_locked
            from apps.subscriptions.models import CreditBalance

            for bal in CreditBalance.objects.select_for_update().filter(subscription=sub, is_expired=False):
                _expire_balance_locked(
                    bal,
                    reason=f"Business '{name}' deleted; business-specific credits expired (never converted to account-wide).",
                    actor=actor,
                    idempotency_key=f"expiry:bizdel:{bal.id}",
                    mark_expired=True,
                )
            SubscriptionHistory.objects.create(
                subscription=sub,
                customer=sub.customer,
                action=SubscriptionHistory.ACTION_DEACTIVATED,
                previous_plan_name=sub.plan_name_snapshot,
                new_plan_name=sub.plan_name_snapshot,
                previous_status=prev_status,
                new_status=sub.status,
                previous_payment_status=sub.payment_status,
                new_payment_status=sub.payment_status,
                previous_amount=sub.subscription_amount,
                new_amount=sub.subscription_amount,
                details={
                    "deleted_business_id": biz_pk,
                    "deleted_business_name": name,
                    "scope": CustomerSubscription.SCOPE_BUSINESS,
                    "source": source,
                },
                notes=(
                    f"Business '{name}' (ID {biz_pk}) deleted (source: {source}); "
                    "business-specific subscription deactivated and preserved for audit/history."
                ),
                changed_by=actor,
            )
            log_admin_action(
                actor=actor,
                action="subscription.business_deleted_deactivated",
                target_type="CustomerSubscription",
                target_id=sub.id,
                target_label=f"{sub.customer.email} — {sub.plan_name_snapshot} ({name})",
                previous_values={
                    "status": prev_status,
                    "is_current": prev_is_current,
                    "business_id": biz_pk,
                    "business_name": name,
                },
                new_values={
                    "status": sub.status,
                    "is_current": False,
                    "scope": CustomerSubscription.SCOPE_BUSINESS,
                    "source": source,
                },
                ip_address=ip_address,
            )
            deactivated.append(sub)
    return deactivated


@transaction.atomic
def record_manual_payment(
    *,
    subscription: CustomerSubscription,
    amount: Decimal,
    payment_date: Optional[date] = None,
    payment_method: str = CustomerSubscription.METHOD_BANK_TRANSFER,
    status: str = CustomerSubscription.PAY_PAID,
    is_received: bool = False,
    reference_number: str = "",
    remarks: str = "",
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
) -> SubscriptionPayment:
    """Record a new manual payment entry (partial, full, pending, overdue, or cancelled)."""
    if amount <= Decimal("0.00"):
        raise SubscriptionError("Payment amount must be greater than zero.")

    validate_payment_consistency(status, bool(is_received))

    locked_sub = CustomerSubscription.objects.select_for_update(of=("self",)).select_related("customer").get(pk=subscription.pk)

    if is_received:
        already_paid = locked_sub.confirmed_amount_paid
        if already_paid + amount > (locked_sub.subscription_amount or Decimal("0.00")):
            remaining = max(Decimal("0.00"), (locked_sub.subscription_amount or Decimal("0.00")) - already_paid)
            raise SubscriptionError(
                f"Payment amount ({amount}) exceeds the remaining outstanding balance ({remaining}). "
                "Overpayments are not allowed; please adjust the subscription amount or payment entry."
            )
        # Ensure single-payment status matches actual balance coverage
        if already_paid + amount < (locked_sub.subscription_amount or Decimal("0.00")) and status == CustomerSubscription.PAY_PAID:
            status = CustomerSubscription.PAY_PARTIALLY_PAID
        elif already_paid + amount == (locked_sub.subscription_amount or Decimal("0.00")) and status == CustomerSubscription.PAY_PARTIALLY_PAID:
            status = CustomerSubscription.PAY_PAID

    payment = SubscriptionPayment.objects.create(
        subscription=locked_sub,
        customer=locked_sub.customer,
        amount=amount,
        payment_date=payment_date or timezone.localdate(),
        payment_method=payment_method,
        status=status,
        is_received=bool(is_received),
        reference_number=(reference_number or "").strip(),
        remarks=(remarks or "").strip(),
        recorded_by=actor,
    )

    PaymentHistory.objects.create(
        payment=payment,
        previous_status="",
        new_status=payment.status,
        previous_is_received=None,
        new_is_received=payment.is_received,
        previous_amount=None,
        new_amount=payment.amount,
        remarks=remarks or "Payment recorded manually.",
        changed_by=actor,
    )

    _recalculate_subscription_payment_status(
        locked_sub,
        actor=actor,
        explicit_status=status,
        notes=f"Payment #{payment.id} recorded ({amount}, {status}, received={payment.is_received}).",
    )

    log_admin_action(
        actor=actor,
        action="payment.recorded",
        target_type="SubscriptionPayment",
        target_id=payment.id,
        target_label=f"{locked_sub.customer.email} — {amount}",
        new_values={
            "subscription_id": locked_sub.id,
            "amount": str(amount),
            "status": status,
            "is_received": bool(is_received),
            "payment_method": payment_method,
            "reference_number": payment.reference_number,
        },
        ip_address=ip_address,
    )
    return payment


@transaction.atomic
def update_payment_status(
    *,
    payment: SubscriptionPayment,
    new_status: str,
    new_is_received: bool,
    reference_number: Optional[str] = None,
    remarks: str = "",
    actor: Optional[User] = None,
    ip_address: Optional[str] = None,
) -> SubscriptionPayment:
    """Update payment status with full PaymentHistory & AdminAuditLog trail (never silently overwrites)."""
    validate_payment_consistency(new_status, bool(new_is_received))

    locked_payment = (
        SubscriptionPayment.objects.select_for_update(of=("self",))
        .select_related("subscription__customer")
        .get(pk=payment.pk)
    )
    prev_status = locked_payment.status
    prev_received = locked_payment.is_received

    # Check overpayment when transitioning an unreceived payment to received
    if new_is_received and not (prev_received and prev_status in RECEIVED_PAYMENT_STATUSES):
        sub = locked_payment.subscription
        already_paid = sub.confirmed_amount_paid
        if already_paid + locked_payment.amount > (sub.subscription_amount or Decimal("0.00")):
            remaining = max(Decimal("0.00"), (sub.subscription_amount or Decimal("0.00")) - already_paid)
            raise SubscriptionError(
                f"Marking payment #{locked_payment.id} ({locked_payment.amount}) received would exceed "
                f"the remaining outstanding balance ({remaining}). Overpayments are not allowed."
            )
        if already_paid + locked_payment.amount < (sub.subscription_amount or Decimal("0.00")) and new_status == CustomerSubscription.PAY_PAID:
            new_status = CustomerSubscription.PAY_PARTIALLY_PAID
        elif already_paid + locked_payment.amount == (sub.subscription_amount or Decimal("0.00")) and new_status == CustomerSubscription.PAY_PARTIALLY_PAID:
            new_status = CustomerSubscription.PAY_PAID

    locked_payment.status = new_status
    locked_payment.is_received = bool(new_is_received)
    if reference_number is not None:
        locked_payment.reference_number = reference_number.strip()
    if remarks:
        locked_payment.remarks = remarks.strip()
    locked_payment.save(update_fields=["status", "is_received", "reference_number", "remarks", "updated_at"])

    PaymentHistory.objects.create(
        payment=locked_payment,
        previous_status=prev_status,
        new_status=locked_payment.status,
        previous_is_received=prev_received,
        new_is_received=locked_payment.is_received,
        previous_amount=locked_payment.amount,
        new_amount=locked_payment.amount,
        remarks=remarks or f"Payment status updated from {prev_status} to {new_status}.",
        changed_by=actor,
    )

    _recalculate_subscription_payment_status(
        locked_payment.subscription,
        actor=actor,
        explicit_status=new_status,
        notes=f"Payment #{locked_payment.id} status changed: {prev_status} -> {new_status}.",
    )

    log_admin_action(
        actor=actor,
        action="payment.status_updated",
        target_type="SubscriptionPayment",
        target_id=locked_payment.id,
        target_label=f"{locked_payment.customer.email} — {locked_payment.amount}",
        previous_values={"status": prev_status, "is_received": prev_received},
        new_values={
            "status": locked_payment.status,
            "is_received": locked_payment.is_received,
            "reference_number": locked_payment.reference_number,
        },
        ip_address=ip_address,
    )
    return locked_payment
