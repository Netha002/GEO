"""Forms for the Admin Portal (Customers, Plans, Manual Subscriptions, Manual Payments, Settings)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from django import forms
from django.utils import timezone

from apps.accounts.models import CustomerProfile, User
from apps.businesses.models import Business
from apps.monitoring.models import PlatformBudgetConfig, ProviderExecution, ProviderPricing
from apps.subscriptions.models import (
    CreditTransaction,
    CustomerSubscription,
    ProviderCreditRate,
    SubscriptionPlan,
)


def _apply_bootstrap(form: forms.BaseForm) -> None:
    for field in form.fields.values():
        if isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs.setdefault("class", "form-check-input")
        elif isinstance(field.widget, forms.CheckboxSelectMultiple):
            field.widget.attrs.pop("class", None)
        elif isinstance(field.widget, forms.Select):
            field.widget.attrs.setdefault("class", "form-select")
        else:
            field.widget.attrs.setdefault("class", "form-control")


class AdminCustomerCreateForm(forms.Form):
    """Create a new Customer account (always assigned role=customer)."""

    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    company_name = forms.CharField(max_length=200, required=False)
    phone_number = forms.CharField(max_length=32, required=False)
    job_title = forms.CharField(max_length=120, required=False)
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean_username(self):
        val = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=val).exists():
            raise forms.ValidationError("A user with this username already exists.")
        return val

    def clean_email(self):
        val = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=val).exists():
            raise forms.ValidationError("A user with this email already exists.")
        return val


class AdminCustomerEditForm(forms.Form):
    """Edit Customer profile/contact information without modifying role or GEO monitoring records."""

    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    company_name = forms.CharField(max_length=200, required=False)
    job_title = forms.CharField(max_length=120, required=False)
    phone_number = forms.CharField(max_length=32, required=False)
    timezone_name = forms.CharField(max_length=64, initial="Asia/Kolkata")
    receive_monthly_reports = forms.BooleanField(required=False)

    def __init__(self, *args, customer: User, **kwargs):
        self.customer = customer
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean_email(self):
        val = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=val).exclude(pk=self.customer.pk).exists():
            raise forms.ValidationError("Another user already uses this email.")
        return val


class SubscriptionPlanForm(forms.ModelForm):
    allowed_platforms = forms.MultipleChoiceField(
        choices=ProviderExecution.PLATFORM_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        initial=[ProviderExecution.PLATFORM_OPENAI, ProviderExecution.PLATFORM_GEMINI],
    )

    class Meta:
        model = SubscriptionPlan
        fields = (
            "name",
            "code",
            "description",
            "monthly_price",
            "annual_price",
            "max_businesses",
            "max_questions_per_business",
            "allowed_platforms",
            "monitoring_frequency_days",
            "monthly_execution_limit",
            "monthly_questions_limit",
            "max_questions_per_run",
            "monthly_openai_request_limit",
            "monthly_gemini_request_limit",
            "monthly_search_limit",
            "max_retry_attempts",
            "monthly_ai_budget_usd",
            "monthly_ai_answer_credits",
            "monthly_ai_question_gen_limit",
            "historical_data_access",
            "competitor_analytics_enabled",
            "monthly_pdf_reports",
            "display_order",
            "is_active",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.allowed_platforms:
            self.initial["allowed_platforms"] = self.instance.allowed_platforms
        _apply_bootstrap(self)

    def clean_allowed_platforms(self):
        vals = list(self.cleaned_data["allowed_platforms"])
        if not vals:
            raise forms.ValidationError("Select at least one allowed AI platform.")
        return vals


class AssignSubscriptionForm(forms.Form):
    customer = forms.ModelChoiceField(queryset=User.objects.none())
    business = forms.ModelChoiceField(
        queryset=Business.objects.none(),
        required=False,
        empty_label="Account-wide (all customer businesses)",
    )
    plan = forms.ModelChoiceField(queryset=SubscriptionPlan.objects.none())
    billing_cycle = forms.ChoiceField(choices=CustomerSubscription.BILLING_CYCLE_CHOICES)
    subscription_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.00"))
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    expiry_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    payment_status = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_STATUS_CHOICES)
    payment_method = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_METHOD_CHOICES)
    reference_number = forms.CharField(max_length=120, required=False)
    initial_payment_amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        help_text="Optional actual amount received now (leave blank if unpaid).",
    )
    initial_payment_received = forms.BooleanField(
        required=False,
        label="Mark initial payment as actually received (counts toward collected revenue)",
    )
    admin_remarks = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = User.objects.filter(role=User.ROLE_CUSTOMER).order_by("first_name", "email")
        self.fields["business"].queryset = Business.objects.select_related("owner").filter(owner__role=User.ROLE_CUSTOMER).order_by("name")
        self.fields["plan"].queryset = SubscriptionPlan.objects.filter(is_active=True).order_by("display_order", "name")
        today = timezone.localdate()
        self.initial.setdefault("start_date", today)
        self.initial.setdefault("expiry_date", today + timedelta(days=30))
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("start_date")
        end = cleaned.get("expiry_date")
        customer = cleaned.get("customer")
        business = cleaned.get("business")
        if start and end and end < start:
            self.add_error("expiry_date", "Expiry date cannot be earlier than start date.")
        if customer and business and business.owner_id != customer.id:
            self.add_error("business", "Selected business does not belong to the selected customer.")
        amount = cleaned.get("subscription_amount")
        pay_status = cleaned.get("payment_status")
        init_amt = cleaned.get("initial_payment_amount") or Decimal("0.00")
        init_rcv = bool(cleaned.get("initial_payment_received"))
        if amount is not None and amount > Decimal("0.00"):
            confirmed = init_amt if init_rcv else Decimal("0.00")
            if init_rcv and init_amt > amount:
                self.add_error("initial_payment_amount", f"Initial payment cannot exceed subscription amount ({amount}).")
            if pay_status == CustomerSubscription.PAY_PAID and confirmed < amount:
                self.add_error("payment_status", "Cannot mark subscription Paid unless full amount is confirmed received.")
            elif pay_status == CustomerSubscription.PAY_PARTIALLY_PAID and confirmed <= Decimal("0.00"):
                self.add_error("payment_status", "Cannot mark subscription Partially Paid without a confirmed received payment.")
            elif pay_status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED) and confirmed > Decimal("0.00"):
                self.add_error("payment_status", f"Status '{pay_status}' conflicts with a confirmed received payment.")
        return cleaned


class ChangeSubscriptionForm(forms.Form):
    plan = forms.ModelChoiceField(queryset=SubscriptionPlan.objects.none())
    billing_cycle = forms.ChoiceField(choices=CustomerSubscription.BILLING_CYCLE_CHOICES)
    subscription_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.00"))
    start_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    expiry_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    payment_status = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_STATUS_CHOICES)
    payment_method = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_METHOD_CHOICES)
    reference_number = forms.CharField(max_length=120, required=False)
    initial_payment_amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
    )
    initial_payment_received = forms.BooleanField(
        required=False,
        label="Mark payment as received",
    )
    admin_remarks = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = SubscriptionPlan.objects.filter(is_active=True).order_by("display_order", "name")
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("start_date") and cleaned.get("expiry_date") and cleaned["expiry_date"] < cleaned["start_date"]:
            self.add_error("expiry_date", "Expiry date cannot be earlier than start date.")
        amount = cleaned.get("subscription_amount")
        pay_status = cleaned.get("payment_status")
        init_amt = cleaned.get("initial_payment_amount") or Decimal("0.00")
        init_rcv = bool(cleaned.get("initial_payment_received"))
        if amount is not None and amount > Decimal("0.00"):
            confirmed = init_amt if init_rcv else Decimal("0.00")
            if init_rcv and init_amt > amount:
                self.add_error("initial_payment_amount", f"Payment cannot exceed subscription amount ({amount}).")
            if pay_status == CustomerSubscription.PAY_PAID and confirmed < amount:
                self.add_error("payment_status", "Cannot mark Paid unless full amount is confirmed received.")
            elif pay_status == CustomerSubscription.PAY_PARTIALLY_PAID and confirmed <= Decimal("0.00"):
                self.add_error("payment_status", "Cannot mark Partially Paid without a confirmed received payment.")
            elif pay_status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED) and confirmed > Decimal("0.00"):
                self.add_error("payment_status", f"Status '{pay_status}' conflicts with a confirmed received payment.")
        return cleaned


class RecordPaymentForm(forms.Form):
    subscription = forms.ModelChoiceField(queryset=CustomerSubscription.objects.none())
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    payment_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    payment_method = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_METHOD_CHOICES)
    status = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_STATUS_CHOICES)
    is_received = forms.BooleanField(
        required=False,
        initial=True,
        label="Payment confirmed received (included in collected revenue & paid balance)",
    )
    reference_number = forms.CharField(max_length=120, required=False)
    remarks = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["subscription"].queryset = (
            CustomerSubscription.objects.select_related("customer", "plan")
            .order_by("-is_current", "-start_date", "-id")
        )
        self.initial.setdefault("payment_date", timezone.localdate())
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        is_received = bool(cleaned.get("is_received"))
        sub = cleaned.get("subscription")
        amount = cleaned.get("amount")
        if status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED) and is_received:
            self.add_error("is_received", f"A '{status}' payment cannot be marked as received.")
        elif status in (CustomerSubscription.PAY_PAID, CustomerSubscription.PAY_PARTIALLY_PAID) and not is_received:
            self.add_error("is_received", f"A '{status}' payment must be confirmed as received.")
        if sub and amount and is_received and amount > sub.outstanding_amount:
            self.add_error("amount", f"Payment exceeds outstanding balance ({sub.outstanding_amount}). Overpayments are not allowed.")
        return cleaned


class UpdatePaymentStatusForm(forms.Form):
    status = forms.ChoiceField(choices=CustomerSubscription.PAYMENT_STATUS_CHOICES)
    is_received = forms.BooleanField(
        required=False,
        label="Payment confirmed received (counts toward collected revenue)",
    )
    reference_number = forms.CharField(max_length=120, required=False)
    remarks = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        is_received = bool(cleaned.get("is_received"))
        if status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED) and is_received:
            self.add_error("is_received", f"A '{status}' payment cannot be marked as received.")
        elif status in (CustomerSubscription.PAY_PAID, CustomerSubscription.PAY_PARTIALLY_PAID) and not is_received:
            self.add_error("is_received", f"A '{status}' payment must be confirmed as received.")
        return cleaned


class AdminProfileSettingsForm(forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()
    company_name = forms.CharField(max_length=200, required=False)
    phone_number = forms.CharField(max_length=32, required=False)
    timezone_name = forms.CharField(max_length=64, initial="Asia/Kolkata")

    def __init__(self, *args, user: User, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean_email(self):
        val = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=val).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("Another account already uses this email.")
        return val


class ProviderPricingForm(forms.ModelForm):
    """Create a new versioned pricing rule (historical APIUsageLog costs are never recalculated)."""

    class Meta:
        model = ProviderPricing
        fields = (
            "provider",
            "model",
            "version_label",
            "input_price_per_million",
            "output_price_per_million",
            "cached_input_price_per_million",
            "reasoning_price_per_million",
            "search_price_per_unit",
            "currency",
            "effective_from",
            "effective_to",
            "is_active",
            "notes",
        )
        widgets = {
            "effective_from": forms.DateInput(attrs={"type": "date"}),
            "effective_to": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        eff_from = cleaned.get("effective_from")
        eff_to = cleaned.get("effective_to")
        if eff_from and eff_to and eff_to < eff_from:
            self.add_error("effective_to", "Effective end date cannot be earlier than start date.")
        for f in (
            "input_price_per_million",
            "output_price_per_million",
            "cached_input_price_per_million",
            "reasoning_price_per_million",
            "search_price_per_unit",
        ):
            val = cleaned.get(f)
            if val is not None and val < Decimal("0"):
                self.add_error(f, "Pricing rates cannot be negative.")
        return cleaned


class PlatformBudgetConfigForm(forms.ModelForm):
    """Configure platform-wide monthly/daily AI spending budgets, alerts, and emergency switches."""

    class Meta:
        model = PlatformBudgetConfig
        fields = (
            "monthly_openai_budget_usd",
            "monthly_gemini_budget_usd",
            "monthly_combined_budget_usd",
            "daily_spending_threshold_usd",
            "warning_threshold_pct",
            "critical_threshold_pct",
            "hard_limit_enabled",
            "openai_emergency_disabled",
            "gemini_emergency_disabled",
            "usd_to_inr_rate",
            "billing_timezone",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        w = cleaned.get("warning_threshold_pct")
        c = cleaned.get("critical_threshold_pct")
        if w is not None and c is not None and w >= c:
            self.add_error("warning_threshold_pct", "Warning percentage must be lower than critical percentage.")
        if c is not None and c > 100:
            self.add_error("critical_threshold_pct", "Critical percentage cannot exceed 100.")
        rate = cleaned.get("usd_to_inr_rate")
        if rate is not None and rate <= Decimal("0"):
            self.add_error("usd_to_inr_rate", "USD to INR conversion rate must be greater than zero.")
        return cleaned


class UsageLogAdjustmentForm(forms.Form):
    """Audited correction form for finalized APIUsageLog entries."""

    token_cost_usd = forms.DecimalField(max_digits=14, decimal_places=8, min_value=Decimal("0"))
    search_cost_usd = forms.DecimalField(max_digits=14, decimal_places=8, min_value=Decimal("0"))
    other_cost_usd = forms.DecimalField(max_digits=14, decimal_places=8, min_value=Decimal("0"))
    adjustment_reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)


class ProviderCreditRateForm(forms.ModelForm):
    """Create a versioned ProviderCreditRate (historical executions retain their frozen rate)."""

    provider = forms.ChoiceField(choices=ProviderExecution.PLATFORM_CHOICES)

    class Meta:
        model = ProviderCreditRate
        fields = (
            "provider",
            "model",
            "operation_type",
            "search_mode",
            "version_label",
            "credits_per_unit",
            "effective_from",
            "effective_to",
            "is_active",
            "notes",
        )
        widgets = {
            "effective_from": forms.DateInput(attrs={"type": "date"}),
            "effective_to": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        eff_from = cleaned.get("effective_from")
        eff_to = cleaned.get("effective_to")
        if eff_from and eff_to and eff_to < eff_from:
            self.add_error("effective_to", "Effective end date cannot be earlier than start date.")
        rate = cleaned.get("credits_per_unit")
        if rate is not None and rate <= Decimal("0"):
            self.add_error("credits_per_unit", "Credit rate per answer must be greater than zero.")
        return cleaned


class AdminCreditAdjustmentForm(forms.Form):
    """Manual Admin AI Answer Credit top-up, adjustment, or correction (no payment gateway)."""

    MANUAL_TX_CHOICES = [
        (CreditTransaction.TX_BONUS_GRANT, "Manual Bonus Grant (Positive Only)"),
        (CreditTransaction.TX_ADMIN_ADJUSTMENT, "Admin Adjustment (+/-)"),
        (CreditTransaction.TX_CORRECTION, "Manual Credit Correction (+/-)"),
    ]

    customer = forms.ModelChoiceField(queryset=User.objects.none())
    subscription = forms.ModelChoiceField(
        queryset=CustomerSubscription.objects.none(),
        help_text="Select the exact Account-Wide or Business-Specific subscription pool to adjust.",
    )
    transaction_type = forms.ChoiceField(choices=MANUAL_TX_CHOICES)
    credit_amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Use positive values to grant credits or negative values for downward adjustments/corrections.",
    )
    reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Required reason or invoice/reference note recorded immutably in the credit ledger & audit log.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = User.objects.filter(role=User.ROLE_CUSTOMER).order_by("first_name", "email")
        self.fields["subscription"].queryset = (
            CustomerSubscription.objects.select_related("customer", "plan", "business")
            .exclude(scope=CustomerSubscription.SCOPE_BUSINESS, business__isnull=True)
            .order_by("-is_current", "-start_date", "-id")
        )
        self.fields["subscription"].label_from_instance = (
            lambda s: f"{s.customer.email} — {s.plan_name_snapshot} [{s.scope_label}] ({s.get_status_display()})"
        )
        _apply_bootstrap(self)

    def clean(self):
        cleaned = super().clean()
        customer = cleaned.get("customer")
        sub = cleaned.get("subscription")
        tx_type = cleaned.get("transaction_type")
        amt = cleaned.get("credit_amount")
        if customer and sub and sub.customer_id != customer.id:
            self.add_error("subscription", "Selected subscription does not belong to the selected customer.")
        if tx_type == CreditTransaction.TX_BONUS_GRANT and amt is not None and amt <= Decimal("0"):
            self.add_error("credit_amount", "Bonus grants must be greater than zero.")
        if amt is not None and amt == Decimal("0"):
            self.add_error("credit_amount", "Credit adjustment amount cannot be zero.")
        if not (cleaned.get("reason") or "").strip():
            self.add_error("reason", "Reason / reference is required.")
        return cleaned
