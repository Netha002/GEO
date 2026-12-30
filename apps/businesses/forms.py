"""Business, Service, Brand Alias, and Competitor management forms."""
from django import forms
from apps.businesses.models import BrandAlias, Business, BusinessService, Competitor


class BusinessCreateForm(forms.ModelForm):
    """Simplified 5-field industry-neutral Business Creation form (no question/answer limits)."""

    services_text = forms.CharField(
        required=False,
        label="Key Services or Products (optional)",
        help_text="Comma-separated list to help generate better questions.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Web Design, Tax Advisory, Dental Implants"}),
    )

    class Meta:
        model = Business
        fields = ("name", "website_url", "category", "city", "country")
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "e.g. Northstar Dental, Acme Cloud, Greenleaf Bakery"}),
            "website_url": forms.URLInput(attrs={"placeholder": "https://yourbusiness.com"}),
            "category": forms.TextInput(attrs={"placeholder": "e.g. Dental Clinic, B2B SaaS, Accounting Firm, Law Practice"}),
            "city": forms.TextInput(attrs={"placeholder": "e.g. Bengaluru, London, Austin"}),
            "country": forms.TextInput(attrs={"placeholder": "e.g. India, United Kingdom, United States"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class BusinessForm(forms.ModelForm):
    services_text = forms.CharField(
        required=False,
        label="Services (comma-separated)",
        help_text="Optional quick entry. You can also manage services individually below.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Consulting, Product Engineering, Support"}),
    )
    aliases_text = forms.CharField(
        required=False,
        label="Brand Aliases (comma-separated)",
        help_text="Alternative names, abbreviations, or trading names.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Northstar Co., NSC"}),
    )

    class Meta:
        model = Business
        fields = (
            "name",
            "website_url",
            "category",
            "description",
            "country",
            "state",
            "city",
            "contact_email",
            "is_active",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control")


class BusinessServiceForm(forms.ModelForm):
    class Meta:
        model = BusinessService
        fields = ("name", "description")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")


class BrandAliasForm(forms.ModelForm):
    class Meta:
        model = BrandAlias
        fields = ("alias_name",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["alias_name"].widget.attrs.setdefault("class", "form-control")


class CompetitorForm(forms.ModelForm):
    alternative_names_text = forms.CharField(
        required=False,
        label="Alternative Names (comma-separated)",
        help_text="Known abbreviations or alternate brand names used in AI answers.",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Apollo Jubilee Hills, Apollo Hospitals"}),
    )

    class Meta:
        model = Competitor
        fields = ("name", "website_url", "category", "location", "is_active")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.alternative_names:
            self.fields["alternative_names_text"].initial = ", ".join(self.instance.alternative_names)
        for name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control")

    def save(self, commit: bool = True) -> Competitor:
        instance = super().save(commit=False)
        raw = self.cleaned_data.get("alternative_names_text", "")
        instance.alternative_names = [a.strip() for a in raw.split(",") if a.strip()]
        if commit:
            instance.save()
        return instance
