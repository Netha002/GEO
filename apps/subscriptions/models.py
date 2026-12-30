"""Subscription plans, manual customer subscriptions, manual payments, histories, and admin audit logs.

No payment gateway or automatic online payment processing is used in this module.
All subscription assignments and payment updates are performed manually by Admin users
with full immutable history and audit logging.
"""
from __future__ import annotations

from decimal import Decimal
from django.conf import settings
from django.db import models
from django.db.models import ProtectedError, Sum
from django.utils import timezone


class SubscriptionPlan(models.Model):
    """Admin-configurable subscription plan definition."""

    code = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=120, unique=True)
    description = models.TextField(blank=True)
    monthly_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    annual_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    max_businesses = models.PositiveIntegerField(default=1)
    max_questions_per_business = models.PositiveIntegerField(default=10)
    allowed_platforms = models.JSONField(default=list)
    monitoring_frequency_days = models.PositiveIntegerField(
        default=7,
        help_text="Minimum interval in days between automated monitoring runs (1=daily, 3=every 3 days, 7=weekly).",
    )
    monthly_execution_limit = models.PositiveIntegerField(default=100)
    monthly_questions_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional monthly cap on benchmark questions processed (blank = unlimited).",
    )
    max_questions_per_run = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional cap on questions included in a single monitoring run (blank = unlimited).",
    )
    monthly_openai_request_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional monthly cap on OpenAI API requests (blank = unlimited).",
    )
    monthly_gemini_request_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional monthly cap on Gemini API requests (blank = unlimited).",
    )
    monthly_search_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional monthly cap on combined billable search/grounding actions (blank = unlimited).",
    )
    max_retry_attempts = models.PositiveSmallIntegerField(
        default=2,
        help_text="Maximum retry attempts per provider execution after initial attempt.",
    )
    monthly_ai_budget_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional monthly estimated AI usage budget in USD (blank = unlimited).",
    )
    monthly_ai_answer_credits = models.PositiveIntegerField(
        default=0,
        help_text="Monthly AI Answer Credits granted per active subscription billing period (0 = none configured).",
    )
    monthly_ai_question_gen_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional monthly limit on AI-assisted benchmark question generation calls (blank = unlimited).",
    )
    historical_data_access = models.BooleanField(default=True)
    competitor_analytics_enabled = models.BooleanField(default=True)
    monthly_pdf_reports = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True, db_index=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_plan"
        ordering = ["display_order", "monthly_price", "name"]

    def to_limits_snapshot(self) -> dict:
        platforms = self.allowed_platforms or ["openai", "gemini"]
        return {
            "max_businesses": int(self.max_businesses),
            "max_questions_per_business": int(self.max_questions_per_business),
            "allowed_platforms": [str(p).strip().lower() for p in platforms if str(p).strip()],
            "monitoring_frequency_days": max(1, int(self.monitoring_frequency_days)),
            "monthly_execution_limit": int(self.monthly_execution_limit),
            "monthly_questions_limit": int(self.monthly_questions_limit) if self.monthly_questions_limit is not None else None,
            "max_questions_per_run": int(self.max_questions_per_run) if self.max_questions_per_run is not None else None,
            "monthly_openai_request_limit": int(self.monthly_openai_request_limit) if self.monthly_openai_request_limit is not None else None,
            "monthly_gemini_request_limit": int(self.monthly_gemini_request_limit) if self.monthly_gemini_request_limit is not None else None,
            "monthly_search_limit": int(self.monthly_search_limit) if self.monthly_search_limit is not None else None,
            "max_retry_attempts": int(self.max_retry_attempts) if self.max_retry_attempts is not None else 2,
            "monthly_ai_budget_usd": str(self.monthly_ai_budget_usd) if self.monthly_ai_budget_usd is not None else None,
            "monthly_ai_answer_credits": int(self.monthly_ai_answer_credits or 0),
            "monthly_ai_question_gen_limit": int(self.monthly_ai_question_gen_limit) if self.monthly_ai_question_gen_limit is not None else None,
            "historical_data_access": bool(self.historical_data_access),
            "competitor_analytics_enabled": bool(self.competitor_analytics_enabled),
            "monthly_pdf_reports": bool(self.monthly_pdf_reports),
            "monthly_price": str(self.monthly_price),
            "annual_price": str(self.annual_price),
        }

    def delete(self, *args, **kwargs):
        if self.subscriptions.exists():
            raise ProtectedError(
                f"Cannot delete plan '{self.name}' because existing customer subscriptions reference it. Deactivate it instead.",
                self.subscriptions.all(),
            )
        return super().delete(*args, **kwargs)

    @property
    def frequency_label(self) -> str:
        if self.monitoring_frequency_days == 1:
            return "Daily"
        if self.monitoring_frequency_days == 7:
            return "Weekly"
        return f"Every {self.monitoring_frequency_days} days"

    def __str__(self) -> str:
        return f"{self.name} ({'Active' if self.is_active else 'Inactive'})"


class CustomerSubscription(models.Model):
    """Manually assigned subscription for a customer (with immutable plan limits snapshot)."""

    CYCLE_MONTHLY = "monthly"
    CYCLE_ANNUAL = "annual"
    CYCLE_CUSTOM = "custom"
    BILLING_CYCLE_CHOICES = [
        (CYCLE_MONTHLY, "Monthly"),
        (CYCLE_ANNUAL, "Annual"),
        (CYCLE_CUSTOM, "Custom"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_EXPIRED = "expired"
    STATUS_DEACTIVATED = "deactivated"
    STATUS_SUPERSEDED = "superseded"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_DEACTIVATED, "Deactivated"),
        (STATUS_SUPERSEDED, "Superseded"),
    ]

    PAY_PENDING = "pending"
    PAY_PARTIALLY_PAID = "partially_paid"
    PAY_PAID = "paid"
    PAY_OVERDUE = "overdue"
    PAY_CANCELLED = "cancelled"
    PAYMENT_STATUS_CHOICES = [
        (PAY_PENDING, "Pending"),
        (PAY_PARTIALLY_PAID, "Partially Paid"),
        (PAY_PAID, "Paid"),
        (PAY_OVERDUE, "Overdue"),
        (PAY_CANCELLED, "Cancelled"),
    ]

    METHOD_BANK_TRANSFER = "bank_transfer"
    METHOD_CASH = "cash"
    METHOD_UPI = "upi"
    METHOD_OTHER = "other"
    PAYMENT_METHOD_CHOICES = [
        (METHOD_BANK_TRANSFER, "Bank Transfer"),
        (METHOD_CASH, "Cash"),
        (METHOD_UPI, "UPI"),
        (METHOD_OTHER, "Other"),
    ]

    SCOPE_ACCOUNT = "account"
    SCOPE_BUSINESS = "business"
    SCOPE_CHOICES = [
        (SCOPE_ACCOUNT, "Account-Wide"),
        (SCOPE_BUSINESS, "Business-Specific"),
    ]

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    scope = models.CharField(
        max_length=20,
        choices=SCOPE_CHOICES,
        default=SCOPE_ACCOUNT,
        db_index=True,
        help_text="Explicit scope; prevents deleted business-specific subscriptions from becoming account-wide.",
    )
    business = models.ForeignKey(
        "businesses.Business",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subscriptions",
        help_text="Optional business scope; leave empty for account-wide subscription.",
    )
    business_name_snapshot = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Preserved business name snapshot for business-specific subscriptions if the business is deleted.",
    )
    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    # Immutable historical plan snapshot preserved even if the plan is later edited
    plan_name_snapshot = models.CharField(max_length=120)
    plan_code_snapshot = models.CharField(max_length=50)
    limits_snapshot = models.JSONField(default=dict)

    billing_cycle = models.CharField(max_length=20, choices=BILLING_CYCLE_CHOICES, default=CYCLE_MONTHLY)
    subscription_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    start_date = models.DateField(db_index=True)
    expiry_date = models.DateField(db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default=PAY_PENDING, db_index=True)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, default=METHOD_BANK_TRANSFER)
    reference_number = models.CharField(max_length=120, blank=True)
    admin_remarks = models.TextField(blank=True)
    is_current = models.BooleanField(default=True, db_index=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_subscriptions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_customer_subscription"
        ordering = ["-is_current", "-start_date", "-id"]
        indexes = [
            models.Index(fields=["customer", "is_current", "status"], name="sub_cust_cur_st_idx"),
            models.Index(fields=["customer", "scope", "is_current", "status"], name="sub_cust_sc_cur_st_idx"),
            models.Index(fields=["expiry_date", "status"], name="sub_exp_st_idx"),
            models.Index(fields=["payment_status"], name="sub_pay_st_idx"),
        ]

    @property
    def confirmed_amount_paid(self) -> Decimal:
        """Sum only confirmed received payments whose status is paid or partially_paid."""
        agg = (
            self.payments.filter(
                is_received=True,
                status__in=[self.PAY_PAID, self.PAY_PARTIALLY_PAID],
            )
            .aggregate(total=Sum("amount"))
        )
        return agg["total"] or Decimal("0.00")

    @property
    def outstanding_amount(self) -> Decimal:
        diff = (self.subscription_amount or Decimal("0.00")) - self.confirmed_amount_paid
        return diff if diff > Decimal("0.00") else Decimal("0.00")

    @property
    def is_business_scoped(self) -> bool:
        return self.scope == self.SCOPE_BUSINESS

    @property
    def scope_label(self) -> str:
        if self.scope == self.SCOPE_BUSINESS:
            if self.business_id and self.business:
                return self.business.name
            if self.business_name_snapshot:
                return f"{self.business_name_snapshot} (Deleted)"
            return "Business-Specific (Deleted)"
        return "Account-Wide"

    @property
    def is_effectively_active(self) -> bool:
        if self.scope == self.SCOPE_BUSINESS and self.business_id is None:
            return False
        today = timezone.localdate()
        return self.status == self.STATUS_ACTIVE and self.is_current and self.start_date <= today <= self.expiry_date

    @property
    def is_expired_by_date(self) -> bool:
        return self.status == self.STATUS_EXPIRED or (
            self.status == self.STATUS_ACTIVE and self.expiry_date < timezone.localdate()
        )

    @property
    def frequency_label(self) -> str:
        days = int((self.limits_snapshot or {}).get("monitoring_frequency_days", self.plan.monitoring_frequency_days))
        if days == 1:
            return "Daily"
        if days == 7:
            return "Weekly"
        return f"Every {days} days"

    def save(self, *args, **kwargs) -> None:
        if self.business_id is not None:
            self.scope = self.SCOPE_BUSINESS
            if not self.business_name_snapshot:
                self.business_name_snapshot = self.business.name
        elif not self.pk and not self.scope:
            self.scope = self.SCOPE_ACCOUNT
        if not self.plan_name_snapshot and self.plan_id:
            self.plan_name_snapshot = self.plan.name
        if not self.plan_code_snapshot and self.plan_id:
            self.plan_code_snapshot = self.plan.code
        if not self.limits_snapshot and self.plan_id:
            self.limits_snapshot = self.plan.to_limits_snapshot()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.customer.username} — {self.plan_name_snapshot} ({self.start_date} to {self.expiry_date})"


class SubscriptionPayment(models.Model):
    """Immutable-style manual payment entry recorded against a CustomerSubscription."""

    subscription = models.ForeignKey(
        CustomerSubscription,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="subscription_payments",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_date = models.DateField(default=timezone.localdate, db_index=True)
    payment_method = models.CharField(
        max_length=20,
        choices=CustomerSubscription.PAYMENT_METHOD_CHOICES,
        default=CustomerSubscription.METHOD_BANK_TRANSFER,
    )
    status = models.CharField(
        max_length=20,
        choices=CustomerSubscription.PAYMENT_STATUS_CHOICES,
        default=CustomerSubscription.PAY_PENDING,
        db_index=True,
    )
    is_received = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Only payments marked as received count toward collected revenue and confirmed paid amount.",
    )
    reference_number = models.CharField(max_length=120, blank=True)
    remarks = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recorded_payments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_payment"
        ordering = ["-payment_date", "-id"]
        indexes = [
            models.Index(fields=["payment_date", "is_received"], name="sub_pay_dt_rcv_idx"),
            models.Index(fields=["customer", "-payment_date"], name="sub_pay_cust_dt_idx"),
            models.Index(fields=["status"], name="sub_pay_status_idx"),
        ]

    def __str__(self) -> str:
        return f"Payment #{self.id} — {self.customer.username} — {self.amount} ({self.status})"


class SubscriptionHistory(models.Model):
    """Audit trail capturing every subscription assignment, renewal, upgrade, downgrade, or status change."""

    ACTION_ASSIGNED = "assigned"
    ACTION_RENEWED = "renewed"
    ACTION_UPGRADED = "upgraded"
    ACTION_DOWNGRADED = "downgraded"
    ACTION_PAYMENT_STATUS_CHANGED = "payment_status_changed"
    ACTION_DEACTIVATED = "deactivated"
    ACTION_EXPIRED = "expired"
    ACTION_UPDATED = "updated"
    ACTION_CHOICES = [
        (ACTION_ASSIGNED, "Assigned"),
        (ACTION_RENEWED, "Renewed"),
        (ACTION_UPGRADED, "Upgraded"),
        (ACTION_DOWNGRADED, "Downgraded"),
        (ACTION_PAYMENT_STATUS_CHANGED, "Payment Status Changed"),
        (ACTION_DEACTIVATED, "Deactivated"),
        (ACTION_EXPIRED, "Expired"),
        (ACTION_UPDATED, "Updated"),
    ]

    subscription = models.ForeignKey(
        CustomerSubscription,
        on_delete=models.CASCADE,
        related_name="history_entries",
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="subscription_history",
    )
    action = models.CharField(max_length=40, choices=ACTION_CHOICES, db_index=True)
    previous_plan_name = models.CharField(max_length=120, blank=True)
    new_plan_name = models.CharField(max_length=120, blank=True)
    previous_status = models.CharField(max_length=20, blank=True)
    new_status = models.CharField(max_length=20, blank=True)
    previous_payment_status = models.CharField(max_length=20, blank=True)
    new_payment_status = models.CharField(max_length=20, blank=True)
    previous_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    new_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="subscription_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "subscriptions_history"
        ordering = ["-changed_at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} for {self.customer.username} at {self.changed_at:%Y-%m-%d %H:%M}"


class PaymentHistory(models.Model):
    """Audit trail capturing every manual payment creation and status change."""

    payment = models.ForeignKey(
        SubscriptionPayment,
        on_delete=models.CASCADE,
        related_name="history_entries",
    )
    previous_status = models.CharField(max_length=20, blank=True)
    new_status = models.CharField(max_length=20)
    previous_is_received = models.BooleanField(null=True, blank=True)
    new_is_received = models.BooleanField(default=False)
    previous_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    new_amount = models.DecimalField(max_digits=12, decimal_places=2)
    remarks = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="payment_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "subscriptions_payment_history"
        ordering = ["-changed_at", "-id"]

    def __str__(self) -> str:
        return f"Payment #{self.payment_id}: {self.previous_status} -> {self.new_status}"


class AdminAuditLog(models.Model):
    """Platform-wide administrative audit log for compliance and operational accountability."""

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="admin_audit_logs",
    )
    action = models.CharField(max_length=80, db_index=True)
    target_type = models.CharField(max_length=60, db_index=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=255, blank=True)
    previous_values = models.JSONField(default=dict, blank=True)
    new_values = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "subscriptions_admin_audit_log"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["target_type", "target_id"], name="admin_audit_tgt_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.action}] {self.target_type}:{self.target_id}"


class ProviderCreditRate(models.Model):
    """Admin-configurable, effective-dated AI Answer Credit rate per provider, model, operation & search mode."""

    OP_ANSWER = "answer"
    OP_QUESTION_GEN = "question_generation"
    OP_REPORT_GEN = "report_generation"
    OP_GROWTH_ASSISTANT = "growth_assistant"
    OP_CONTENT_ASSIST = "content_assist"
    OPERATION_CHOICES = [
        (OP_ANSWER, "Benchmark Answer"),
        (OP_QUESTION_GEN, "AI Question Generation"),
        (OP_REPORT_GEN, "AI Report Generation"),
        (OP_GROWTH_ASSISTANT, "AI Growth Assistant"),
        (OP_CONTENT_ASSIST, "AI Roadmap & Content Assist"),
    ]

    SEARCH_ENABLED = "search_enabled"
    SEARCH_NON_SEARCH = "non_search"
    SEARCH_ANY = "any"
    SEARCH_MODE_CHOICES = [
        (SEARCH_ENABLED, "Search / Grounding Enabled"),
        (SEARCH_NON_SEARCH, "Non-Search"),
        (SEARCH_ANY, "Any Mode"),
    ]

    provider = models.CharField(max_length=32, db_index=True)
    model = models.CharField(max_length=120, db_index=True)
    operation_type = models.CharField(max_length=32, choices=OPERATION_CHOICES, default=OP_ANSWER, db_index=True)
    search_mode = models.CharField(max_length=24, choices=SEARCH_MODE_CHOICES, default=SEARCH_ENABLED, db_index=True)
    version_label = models.CharField(max_length=40, help_text="Unique version identifier (e.g. v1-default).")
    credits_per_unit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Customer-facing AI Answer Credits charged per successful usable answer.",
    )
    effective_from = models.DateField(default=timezone.localdate, db_index=True)
    effective_to = models.DateField(null=True, blank=True, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    is_placeholder = models.BooleanField(
        default=False,
        help_text="True for illustrative seeded rates that Admin should verify before production launch.",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_credit_rates",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="updated_credit_rates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_provider_credit_rate"
        ordering = ["provider", "model", "operation_type", "-effective_from", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "model", "operation_type", "search_mode", "version_label"],
                name="uniq_credit_rate_version",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider}/{self.model} [{self.operation_type}/{self.search_mode}] = {self.credits_per_unit} cr ({self.version_label})"


class CreditBalance(models.Model):
    """Authoritative period-scoped AI Answer Credit pool locked via SELECT FOR UPDATE on every mutation."""

    subscription = models.ForeignKey(
        CustomerSubscription,
        on_delete=models.PROTECT,
        related_name="credit_balances",
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="credit_balances",
    )
    scope = models.CharField(
        max_length=20,
        choices=CustomerSubscription.SCOPE_CHOICES,
        default=CustomerSubscription.SCOPE_ACCOUNT,
        db_index=True,
    )
    business = models.ForeignKey(
        "businesses.Business",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_balances",
    )
    business_name_snapshot = models.CharField(max_length=255, blank=True, default="")
    period_start = models.DateField(db_index=True)
    period_end = models.DateField(db_index=True)
    granted_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    bonus_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    reserved_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    consumed_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    released_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    expired_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    available_credits = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    is_expired = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "subscriptions_credit_balance"
        ordering = ["-period_start", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "period_start", "period_end"],
                name="uniq_credit_balance_sub_period",
            ),
            models.CheckConstraint(condition=models.Q(available_credits__gte=0), name="chk_credit_avail_nonneg"),
            models.CheckConstraint(condition=models.Q(reserved_credits__gte=0), name="chk_credit_reserved_nonneg"),
            models.CheckConstraint(condition=models.Q(consumed_credits__gte=0), name="chk_credit_consumed_nonneg"),
        ]
        indexes = [
            models.Index(fields=["customer", "scope", "-period_start"], name="cred_bal_cust_sc_dt_idx"),
            models.Index(fields=["business", "-period_start"], name="cred_bal_biz_dt_idx"),
        ]

    @property
    def total_allowance(self) -> Decimal:
        return (self.granted_credits or Decimal("0.00")) + (self.bonus_credits or Decimal("0.00"))

    @property
    def utilization_pct(self) -> float:
        tot = self.total_allowance
        if not tot or tot <= Decimal("0.00"):
            return 0.0
        used = (self.consumed_credits or Decimal("0.00")) + (self.reserved_credits or Decimal("0.00"))
        return min(100.0, round(float((used / tot) * Decimal("100")), 1))

    @property
    def scope_label(self) -> str:
        if self.scope == CustomerSubscription.SCOPE_BUSINESS:
            if self.business_id and self.business:
                return self.business.name
            if self.business_name_snapshot:
                return f"{self.business_name_snapshot} (Deleted)"
            return "Business-Specific (Deleted)"
        return "Account-Wide"

    def __str__(self) -> str:
        return f"Credits {self.customer.username} [{self.scope_label}] {self.period_start}..{self.period_end} avail={self.available_credits}"


_SET_NULL_TX_FIELDS = frozenset({
    "business", "business_id",
    "monitoring_run", "monitoring_run_id",
    "provider_execution", "provider_execution_id",
    "credit_rate", "credit_rate_id",
    "actor", "actor_id",
})


class ImmutableCreditTransactionQuerySet(models.QuerySet):
    """Prevent bulk deletion or financial mutation of immutable CreditTransaction ledger records."""

    def delete(self):
        raise ValueError(
            "CreditTransaction ledger records are immutable and cannot be bulk-deleted; "
            "create compensating adjustment transactions instead."
        )

    def update(self, **kwargs):
        # Allow Django Collector SET_NULL only for optional nullable FK references.
        if kwargs and set(kwargs.keys()).issubset(_SET_NULL_TX_FIELDS) and all(v is None for v in kwargs.values()):
            return super().update(**kwargs)
        raise ValueError(
            "CreditTransaction ledger records are immutable and cannot be bulk-updated; "
            "create compensating adjustment transactions instead."
        )


class ImmutableCreditTransactionManager(models.Manager.from_queryset(ImmutableCreditTransactionQuerySet)):
    pass


class CreditTransaction(models.Model):
    """Immutable ledger capturing every AI Answer Credit grant, reservation, consumption, release, expiry & adjustment."""

    TX_MONTHLY_GRANT = "monthly_grant"
    TX_RESERVATION = "reservation"
    TX_CONSUMPTION = "consumption"
    TX_RELEASE = "release"
    TX_EXPIRY = "expiry"
    TX_ADMIN_ADJUSTMENT = "admin_adjustment"
    TX_BONUS_GRANT = "bonus_grant"
    TX_CORRECTION = "correction"
    TX_TYPE_CHOICES = [
        (TX_MONTHLY_GRANT, "Monthly Grant"),
        (TX_RESERVATION, "Credit Reservation"),
        (TX_CONSUMPTION, "Credit Consumption"),
        (TX_RELEASE, "Reservation Release"),
        (TX_EXPIRY, "Expiry"),
        (TX_ADMIN_ADJUSTMENT, "Admin Adjustment"),
        (TX_BONUS_GRANT, "Manual Bonus Grant"),
        (TX_CORRECTION, "Manual Credit Correction"),
    ]

    balance = models.ForeignKey(
        CreditBalance,
        on_delete=models.PROTECT,
        related_name="transactions",
    )
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="credit_transactions",
    )
    business = models.ForeignKey(
        "businesses.Business",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_transactions",
    )
    business_name_snapshot = models.CharField(max_length=255, blank=True, default="")
    subscription = models.ForeignKey(
        CustomerSubscription,
        on_delete=models.PROTECT,
        related_name="credit_transactions",
    )
    monitoring_run = models.ForeignKey(
        "monitoring.MonitoringRun",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_transactions",
    )
    provider_execution = models.ForeignKey(
        "monitoring.ProviderExecution",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_transactions",
    )
    credit_rate = models.ForeignKey(
        ProviderCreditRate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="credit_transactions",
    )
    provider = models.CharField(max_length=32, blank=True, db_index=True)
    model_identifier = models.CharField(max_length=120, blank=True)
    rate_applied = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    transaction_type = models.CharField(max_length=32, choices=TX_TYPE_CHOICES, db_index=True)
    credit_amount = models.DecimalField(max_digits=12, decimal_places=2)
    previous_balance = models.DecimalField(max_digits=12, decimal_places=2)
    resulting_balance = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="acted_credit_transactions",
    )
    idempotency_key = models.CharField(max_length=180, unique=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = ImmutableCreditTransactionManager()

    class Meta:
        db_table = "subscriptions_credit_transaction"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["customer", "-created_at"], name="cred_tx_cust_dt_idx"),
            models.Index(fields=["business", "-created_at"], name="cred_tx_biz_dt_idx"),
            models.Index(fields=["transaction_type", "-created_at"], name="cred_tx_type_dt_idx"),
        ]

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding:
            raise ValueError("CreditTransaction ledger records are immutable; create an adjustment transaction instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(
            "CreditTransaction ledger records are immutable and cannot be deleted; "
            "create a compensating adjustment transaction instead."
        )

    def __str__(self) -> str:
        return f"[{self.transaction_type}] {self.credit_amount} cr ({self.customer.username})"
