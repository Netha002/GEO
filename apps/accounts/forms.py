"""Authentication, registration, and account settings forms."""
from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm, UserCreationForm

from apps.accounts.models import AccessRequest, CustomerProfile, User


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=False)
    company_name = forms.CharField(max_length=200, required=False)

    class Meta:
        model = User
        fields = ("username", "email", "first_name", "last_name", "company_name", "password1", "password2")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def save(self, commit: bool = True) -> User:
        user = super().save(commit=commit)
        if commit:
            profile, _ = CustomerProfile.objects.get_or_create(user=user)
            profile.company_name = self.cleaned_data.get("company_name", "")
            profile.save(update_fields=["company_name", "updated_at"])
        return user


class StyledLoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class UserAccountForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("first_name", "last_name", "email")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


COMMON_TIMEZONES = [
    "Asia/Kolkata",
    "UTC",
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "Europe/London",
    "Europe/Berlin",
    "Europe/Paris",
    "Asia/Dubai",
    "Asia/Singapore",
    "Asia/Tokyo",
    "Australia/Sydney",
    "Pacific/Auckland",
]


class CustomerProfileForm(forms.ModelForm):
    class Meta:
        model = CustomerProfile
        fields = ("company_name", "job_title", "phone_number", "timezone_name", "receive_monthly_reports")
        widgets = {
            "timezone_name": forms.TextInput(attrs={"list": "ianaTimezoneList", "placeholder": "e.g. Asia/Kolkata"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control")

    def clean_timezone_name(self):
        from zoneinfo import available_timezones

        val = (self.cleaned_data.get("timezone_name") or "").strip()
        if not val or val not in available_timezones():
            raise forms.ValidationError(
                "Please enter a valid IANA timezone (e.g. Asia/Kolkata, America/New_York, Europe/London)."
            )
        return val


class AccessRequestForm(forms.ModelForm):
    """Public industry-neutral access request form with honeypot spam guard."""

    company_website_confirm = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
        label="",
    )

    class Meta:
        model = AccessRequest
        fields = (
            "full_name",
            "email",
            "business_name",
            "website_url",
            "industry_category",
            "city",
            "country",
            "phone_number",
            "notes",
        )
        widgets = {
            "full_name": forms.TextInput(attrs={"placeholder": "Your full name"}),
            "email": forms.EmailInput(attrs={"placeholder": "you@company.com"}),
            "business_name": forms.TextInput(attrs={"placeholder": "e.g. Northstar Dental, Acme Cloud"}),
            "website_url": forms.URLInput(attrs={"placeholder": "https://yourbusiness.com"}),
            "industry_category": forms.TextInput(attrs={"placeholder": "e.g. Dental Clinic, B2B SaaS, Law Firm"}),
            "city": forms.TextInput(attrs={"placeholder": "e.g. Bengaluru, London, Austin"}),
            "country": forms.TextInput(attrs={"placeholder": "e.g. India, United Kingdom, United States"}),
            "phone_number": forms.TextInput(attrs={"placeholder": "Optional phone number"}),
            "notes": forms.Textarea(attrs={"rows": 2, "placeholder": "Optional note about your goals or number of businesses"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if name != "company_website_confirm":
                field.widget.attrs.setdefault("class", "form-control")

    def clean_company_website_confirm(self):
        value = self.cleaned_data.get("company_website_confirm", "")
        if value:
            raise forms.ValidationError("Spam submission blocked.")
        return value


class AccountActivationPasswordForm(SetPasswordForm):
    """Password setup form used on single-use expiring activation links."""

    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")
