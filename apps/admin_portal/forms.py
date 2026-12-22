"""Forms for the Admin Portal (Customers, Plans, Manual Subscriptions, Manual Payments, Settings)."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from django import forms
from django.utils import timezone

from apps.accounts.models import CustomerProfile, User
from apps.businesses.models import Business
from apps.monitoring.models import ProviderExecution
from apps.subscriptions.models import CustomerSubscription, SubscriptionPlan


def _apply_bootstrap(form: forms.BaseForm) -> None:
    for field in form.fields.values():
        if isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs.setdefault("class", "form-check-input")
        elif isinstance(field.widget, forms.CheckboxSelectMultiple):
            field.widget.attrs.setdefault("class", "form-check-input")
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

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        is_received = bool(cleaned.get("is_received"))
        if status in (CustomerSubscription.PAY_PENDING, CustomerSubscription.PAY_OVERDUE, CustomerSubscription.PAY_CANCELLED) and is_received:
            self.add_error("is_received", f"A '{status}' payment cannot be marked as received.")
        elif status in (CustomerSubscription.PAY_PAID, CustomerSubscription.PAY_PARTIALLY_PAID) and not is_received:
            self.add_error("is_received", f"A '{status}' payment must be confirmed as received.")
        return cleaned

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
