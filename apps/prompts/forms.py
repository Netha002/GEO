"""GEO prompt management and benchmark approval forms."""
from django import forms
from apps.prompts.models import GeoPrompt


class GeoPromptForm(forms.ModelForm):
    class Meta:
        model = GeoPrompt
        fields = ("question_text", "category", "is_active")
        widgets = {
            "question_text": forms.Textarea(attrs={"rows": 2, "placeholder": "e.g. Which are the best cardiology hospitals in Hyderabad?"}),
        }

    def __init__(self, *args, business=None, **kwargs):
        super().__init__(*args, **kwargs)
        if business is not None:
            cat = (business.category or "service provider").strip().lower()
            loc = (business.city or business.state or business.country or "your area").strip()
            self.fields["question_text"].widget.attrs["placeholder"] = (
                f"e.g. Which are the best {cat} options in {loc}?"
            )
        for name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control")


class GenerateQuestionsForm(forms.Form):
    MODE_TEMPLATE = "template"
    MODE_AI = "ai_assisted"
    mode = forms.ChoiceField(
        choices=[
            (MODE_TEMPLATE, "Quick Templates (Recommended)"),
            (MODE_AI, "AI-Assisted (Custom Phrasing)"),
        ],
        initial=MODE_TEMPLATE,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    count = forms.IntegerField(
        min_value=10,
        max_value=20,
        initial=12,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )


class ApprovePromptSetForm(forms.Form):
    label = forms.CharField(
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Q4 Benchmark Set"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "Notes about changes in this version"}),
    )
